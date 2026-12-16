from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from functools import wraps
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from tests.benchmark.models import ZeroTokenAudit


_DEFAULT_LLM_PORT = 11434
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _normalize_host(host: str | None) -> str:
    if not host:
        return ""
    return host.strip().lower().strip("[]")


def is_loopback_host(host: str | None) -> bool:
    normalized = _normalize_host(host)
    if not normalized:
        return False
    if normalized in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _endpoint_key(url: str) -> tuple[str, int | None, str]:
    parsed = urlsplit(url)
    host = _normalize_host(parsed.hostname)
    port = parsed.port
    if port is None:
        if parsed.scheme.lower() == "https":
            port = 443
        elif parsed.scheme.lower() == "http":
            port = 80
    canonical_host = "127.0.0.1" if is_loopback_host(host) else host
    return canonical_host, port, parsed.path.lower()


def is_llm_or_external_url(
    url_or_request: Any,
    configured_llm_endpoints: Iterable[str] = (),
) -> bool:
    """Return True if URL targets a non-loopback host or a configured LLM/Ollama endpoint."""
    raw_url = getattr(url_or_request, "full_url", None) or str(url_or_request or "")
    if not raw_url:
        return False
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return False

    host = _normalize_host(parsed.hostname)
    if not is_loopback_host(host):
        return True

    target_host, target_port, target_path = _endpoint_key(raw_url)
    if target_port == _DEFAULT_LLM_PORT or "/chat/completions" in target_path:
        return True

    for endpoint in configured_llm_endpoints:
        ep_host, ep_port, _ = _endpoint_key(str(endpoint))
        if ep_host and ep_host == target_host and (ep_port is None or ep_port == target_port):
            return True

    return False


class ZeroTokenReplayAuditor:
    """In-process auditor counting actual planner, vision, and LLM HTTP invocations."""

    def __init__(self, configured_llm_endpoints: Iterable[str] = ()) -> None:
        self.configured_llm_endpoints = tuple(str(x) for x in configured_llm_endpoints if x)
        self.planner_llm_calls = 0
        self.vision_llm_calls = 0
        self.outbound_llm_requests = 0
        self.observed_urls: list[str] = []
        self._orig_propose: Any = None
        self._orig_analyze: Any = None
        self._orig_urlopen: Any = None
        self._llm_cls: Any = None
        self._vision_cls: Any = None

    def __enter__(self) -> "ZeroTokenReplayAuditor":
        from src.orchestration import llm_client as llm_mod
        from src.orchestration import vision_client as vision_mod

        auditor = self
        self._llm_cls = llm_mod.OpenAICompatibleLLMClient
        self._vision_cls = vision_mod.OpenAICompatibleVisionClient
        self._orig_propose = self._llm_cls.propose
        self._orig_analyze = self._vision_cls.analyze
        self._orig_urlopen = urllib.request.urlopen

        @wraps(self._orig_propose)
        async def counted_propose(client_self: Any, prompt: str) -> Any:
            auditor.planner_llm_calls += 1
            return await auditor._orig_propose(client_self, prompt)

        @wraps(self._orig_analyze)
        async def counted_analyze(client_self: Any, redacted_png: bytes, **kwargs: Any) -> Any:
            auditor.vision_llm_calls += 1
            return await auditor._orig_analyze(client_self, redacted_png, **kwargs)

        @wraps(self._orig_urlopen)
        def counted_urlopen(url: Any, *args: Any, **kwargs: Any) -> Any:
            if is_llm_or_external_url(url, auditor.configured_llm_endpoints):
                raw_url = getattr(url, "full_url", None) or str(url)
                auditor.outbound_llm_requests += 1
                auditor.observed_urls.append(raw_url)
            return auditor._orig_urlopen(url, *args, **kwargs)

        self._llm_cls.propose = counted_propose
        self._vision_cls.analyze = counted_analyze
        urllib.request.urlopen = counted_urlopen
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self._llm_cls is not None and self._orig_propose is not None:
            self._llm_cls.propose = self._orig_propose
        if self._vision_cls is not None and self._orig_analyze is not None:
            self._vision_cls.analyze = self._orig_analyze
        if self._orig_urlopen is not None:
            urllib.request.urlopen = self._orig_urlopen

    def build_audit(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        retry_tokens: int = 0,
        audit_source: str = "runtime_hook",
    ) -> ZeroTokenAudit:
        verified = (
            self.planner_llm_calls == 0
            and self.vision_llm_calls == 0
            and self.outbound_llm_requests == 0
            and input_tokens == 0
            and output_tokens == 0
            and retry_tokens == 0
        )
        return ZeroTokenAudit(
            planner_llm_calls=self.planner_llm_calls,
            vision_llm_calls=self.vision_llm_calls,
            outbound_llm_requests=self.outbound_llm_requests,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            retry_tokens=retry_tokens,
            observed_urls=list(self.observed_urls),
            audit_source=audit_source,
            verified_zero_token=verified,
        )


_SUBPROCESS_PLUGIN_CODE = '''from __future__ import annotations
import json
import os
import urllib.request
from functools import wraps
from pathlib import Path

from tests.benchmark.zero_token_audit import is_llm_or_external_url

_COUNTS = {
    "planner_llm_calls": 0,
    "vision_llm_calls": 0,
    "outbound_llm_requests": 0,
    "observed_urls": [],
}
_RESTORE = []


def pytest_configure(config):
    endpoints = json.loads(os.environ.get("AI_QA_AUDIT_LLM_ENDPOINTS", "[]"))
    orig_urlopen = urllib.request.urlopen

    @wraps(orig_urlopen)
    def counted_urlopen(url, *args, **kwargs):
        if is_llm_or_external_url(url, endpoints):
            _COUNTS["outbound_llm_requests"] += 1
            _COUNTS["observed_urls"].append(getattr(url, "full_url", None) or str(url))
        return orig_urlopen(url, *args, **kwargs)

    urllib.request.urlopen = counted_urlopen
    _RESTORE.append((urllib.request, "urlopen", orig_urlopen))

    try:
        from src.orchestration import llm_client as llm_mod
        orig_propose = llm_mod.OpenAICompatibleLLMClient.propose

        @wraps(orig_propose)
        async def counted_propose(self, prompt):
            _COUNTS["planner_llm_calls"] += 1
            return await orig_propose(self, prompt)

        llm_mod.OpenAICompatibleLLMClient.propose = counted_propose
        _RESTORE.append((llm_mod.OpenAICompatibleLLMClient, "propose", orig_propose))
        if hasattr(llm_mod, "urlopen"):
            orig_llm_urlopen = llm_mod.urlopen

            @wraps(orig_llm_urlopen)
            def counted_llm_urlopen(url, *args, **kwargs):
                if is_llm_or_external_url(url, endpoints):
                    _COUNTS["outbound_llm_requests"] += 1
                    _COUNTS["observed_urls"].append(getattr(url, "full_url", None) or str(url))
                return orig_llm_urlopen(url, *args, **kwargs)

            llm_mod.urlopen = counted_llm_urlopen
            _RESTORE.append((llm_mod, "urlopen", orig_llm_urlopen))
    except Exception:
        pass

    try:
        from src.orchestration import vision_client as vision_mod
        orig_analyze = vision_mod.OpenAICompatibleVisionClient.analyze

        @wraps(orig_analyze)
        async def counted_analyze(self, redacted_png, **kwargs):
            _COUNTS["vision_llm_calls"] += 1
            return await orig_analyze(self, redacted_png, **kwargs)

        vision_mod.OpenAICompatibleVisionClient.analyze = counted_analyze
        _RESTORE.append((vision_mod.OpenAICompatibleVisionClient, "analyze", orig_analyze))
        if hasattr(vision_mod, "urlopen"):
            orig_vis_urlopen = vision_mod.urlopen

            @wraps(orig_vis_urlopen)
            def counted_vis_urlopen(url, *args, **kwargs):
                if is_llm_or_external_url(url, endpoints):
                    _COUNTS["outbound_llm_requests"] += 1
                    _COUNTS["observed_urls"].append(getattr(url, "full_url", None) or str(url))
                return orig_vis_urlopen(url, *args, **kwargs)

            vision_mod.urlopen = counted_vis_urlopen
            _RESTORE.append((vision_mod, "urlopen", orig_vis_urlopen))
    except Exception:
        pass


def pytest_sessionfinish(session, exitstatus):
    for obj, attr, orig in reversed(_RESTORE):
        setattr(obj, attr, orig)
    out_path = os.environ.get("AI_QA_ZERO_TOKEN_AUDIT_PATH")
    if out_path:
        Path(out_path).write_text(json.dumps(_COUNTS), encoding="utf-8")
'''


def run_compiled_suite_with_zero_token_audit(
    suite_dir: Path,
    *,
    repo_root: Path | None = None,
    env_overrides: dict[str, str] | None = None,
    configured_llm_endpoints: Iterable[str] = (),
    timeout_seconds: int = 120,
) -> tuple[subprocess.CompletedProcess[str], ZeroTokenAudit]:
    """Execute a compiled pytest suite in a subprocess with active zero-token call auditing."""
    resolved_suite = Path(suite_dir).resolve()
    resolved_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    with tempfile.TemporaryDirectory(prefix="ai_qa_zt_audit_") as tmp:
        tmp_path = Path(tmp)
        plugin_path = tmp_path / "ai_qa_zero_token_plugin.py"
        audit_path = tmp_path / "audit.json"
        plugin_path.write_text(_SUBPROCESS_PLUGIN_CODE, encoding="utf-8")

        env = os.environ.copy()
        env.pop("OPENAI_API_KEY", None)
        env.pop("DOCKER_HOST", None)
        if env_overrides:
            env.update(env_overrides)
        existing_pp = env.get("PYTHONPATH", "")
        pp_parts = [str(resolved_suite), str(tmp_path), str(resolved_root)]
        if existing_pp:
            pp_parts.append(existing_pp)
        env["PYTHONPATH"] = os.pathsep.join(pp_parts)
        env["AI_QA_ZERO_TOKEN_AUDIT_PATH"] = str(audit_path)
        env["AI_QA_AUDIT_LLM_ENDPOINTS"] = json.dumps(
            [str(ep) for ep in configured_llm_endpoints if ep]
        )

        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "ai_qa_zero_token_plugin",
                "-v",
                "tests",
            ],
            cwd=resolved_suite,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )

        if not audit_path.is_file():
            return proc, ZeroTokenAudit(
                planner_llm_calls=0,
                vision_llm_calls=0,
                outbound_llm_requests=0,
                input_tokens=0,
                output_tokens=0,
                retry_tokens=0,
                audit_source="subprocess_plugin_missing",
                verified_zero_token=False,
            )

        data = json.loads(audit_path.read_text(encoding="utf-8"))
        planner_calls = int(data.get("planner_llm_calls", 0))
        vision_calls = int(data.get("vision_llm_calls", 0))
        outbound_requests = int(data.get("outbound_llm_requests", 0))
        observed_urls = [str(u) for u in data.get("observed_urls", [])]
        verified = (
            planner_calls == 0
            and vision_calls == 0
            and outbound_requests == 0
        )
        audit = ZeroTokenAudit(
            planner_llm_calls=planner_calls,
            vision_llm_calls=vision_calls,
            outbound_llm_requests=outbound_requests,
            input_tokens=0,
            output_tokens=0,
            retry_tokens=0,
            observed_urls=observed_urls,
            audit_source="subprocess_plugin",
            verified_zero_token=verified,
        )
        return proc, audit
