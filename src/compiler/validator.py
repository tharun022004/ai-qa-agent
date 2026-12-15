from __future__ import annotations

import ast
import base64
import ipaddress
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

from src.models.ir import TestWorkflowIR


class ValidationError(RuntimeError):
    pass


class ContainerIsolationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ValidationReport:
    ir_valid: bool
    syntax_valid: bool
    imports_valid: bool
    collected: bool
    collection_output: str = ""
    stage: Literal["static_validation"] = "static_validation"
    trusted_for_execution: bool = False


BLOCKED_EGRESS_CIDRS: tuple[str, ...] = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
)
BLOCKED_METADATA_HOSTS: tuple[str, ...] = (
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "169.254.170.2",
)


@dataclass(frozen=True)
class BrowserEgressPolicy:
    allowed_domains: tuple[str, ...]
    blocked_cidrs: tuple[str, ...]
    blocked_metadata_hosts: tuple[str, ...]
    host_resolver_rules: str
    pac_script: str
    proxy_pac_url: str


def _is_metadata_or_private_host(host: str) -> bool:
    lowered = host.strip().lower().strip("[]")
    if lowered in BLOCKED_METADATA_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved


def build_egress_rules(allowed_domains: Iterable[str]) -> BrowserEgressPolicy:
    """Stage 2 browser-level outbound network egress rules."""
    normalized: list[str] = []
    for raw in allowed_domains:
        host = str(raw).strip().rstrip(".").lower()
        if not host or "*" in host or "/" in host or ":" in host:
            continue
        if host in BLOCKED_METADATA_HOSTS:
            continue
        if _is_metadata_or_private_host(host) and host not in {"127.0.0.1"}:
            continue
        if host not in normalized:
            normalized.append(host)

    exclude_hosts = list(normalized)
    resolver_rules = ", ".join(
        ["MAP * ~NOTFOUND", *(f"EXCLUDE {host}" for host in exclude_hosts)]
    )
    allowed_json = json.dumps(normalized)
    metadata_json = json.dumps(list(BLOCKED_METADATA_HOSTS))
    pac_script = (
        "function FindProxyForURL(url, host) {"
        "  var h = String(host || '').toLowerCase().replace(/^\\[|\\]$/g, '');"
        f"  var allowed = {allowed_json};"
        f"  var metadataHosts = {metadata_json};"
        "  for (var i = 0; i < metadataHosts.length; i++) {"
        "    if (h === metadataHosts[i]) return 'PROXY 127.0.0.1:0';"
        "  }"
        "  for (var j = 0; j < allowed.length; j++) {"
        "    if (h === allowed[j]) return 'DIRECT';"
        "  }"
        "  if (/^(10\\.|192\\.168\\.|169\\.254\\.|127\\.|0\\.)/.test(h) || "
        "      /^172\\.(1[6-9]|2[0-9]|3[0-1])\\./.test(h) || "
        "      h === '::1' || /^(fc|fd|fe80)/i.test(h) || h === 'localhost') {"
        "    return 'PROXY 127.0.0.1:0';"
        "  }"
        "  return 'PROXY 127.0.0.1:0';"
        "}"
    )
    encoded_pac = base64.b64encode(pac_script.encode("utf-8")).decode("ascii")
    proxy_pac_url = f"data:application/x-ns-proxy-autoconfig;base64,{encoded_pac}"
    return BrowserEgressPolicy(
        allowed_domains=tuple(normalized),
        blocked_cidrs=BLOCKED_EGRESS_CIDRS,
        blocked_metadata_hosts=BLOCKED_METADATA_HOSTS,
        host_resolver_rules=resolver_rules,
        pac_script=pac_script,
        proxy_pac_url=proxy_pac_url,
    )


@dataclass(frozen=True)
class ContainerReplayConfig:
    image: str = "ai-qa-agent-replay:latest"
    cpus: str = "1.0"
    memory: str = "1g"
    pids_limit: int = 128
    timeout_seconds: int = 180
    user: str = "65534:65534"


class ContainerReplayRunner:
    """Stage 2 restricted headless container runner for automated replay."""

    def __init__(self, config: ContainerReplayConfig | None = None) -> None:
        self.config = config or ContainerReplayConfig()

    @staticmethod
    def is_docker_available() -> tuple[bool, str]:
        docker_bin = shutil.which("docker")
        if not docker_bin:
            return False, "Docker CLI is not installed or not on PATH"
        try:
            probe = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"Docker daemon probe failed: {exc}"
        if probe.returncode != 0:
            detail = (probe.stderr or probe.stdout or "").strip()
            return False, detail or "Docker daemon is not reachable"
        return True, (probe.stdout or "").strip()

    def build_container_command(
        self,
        *,
        suite_dir: Path,
        egress_policy: BrowserEgressPolicy,
        secret_env: dict[str, str],
        visible_browser: bool = False,
    ) -> list[str]:
        if visible_browser:
            raise ContainerIsolationError(
                "Containerized replay supports headless execution only"
            )
        resolved_suite = Path(suite_dir).resolve()
        if not resolved_suite.is_dir():
            raise ContainerIsolationError("Replay suite directory does not exist")

        stripped_env = {
            "AI_QA_HEADLESS": "1",
            "AI_QA_DEMO_HOLD_SECONDS": "0",
            "AI_QA_ALLOWED_DOMAINS": ",".join(egress_policy.allowed_domains),
            "AI_QA_HOST_RESOLVER_RULES": egress_policy.host_resolver_rules,
            "AI_QA_PROXY_PAC_URL": egress_policy.proxy_pac_url,
            "HOME": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for key, value in secret_env.items():
            if key in {"OPENAI_API_KEY", "DOCKER_HOST"}:
                continue
            stripped_env[key] = value

        command = [
            "docker",
            "run",
            "--rm",
            "--init",
            "--user",
            self.config.user,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=512m",
            "--tmpfs",
            "/home/nobody:rw,noexec,nosuid,size=128m",
            "--cpus",
            self.config.cpus,
            "--memory",
            self.config.memory,
            "--pids-limit",
            str(self.config.pids_limit),
            "-v",
            f"{resolved_suite}:/workspace:ro",
            "-w",
            "/workspace",
        ]
        for key in sorted(stripped_env):
            command.extend(["-e", f"{key}={stripped_env[key]}"])
        command.extend([
            self.config.image,
            "python",
            "-m",
            "pytest",
            "-v",
            "/workspace",
        ])
        return command


ALLOWED_IMPORT_ROOTS = {"os", "re", "pytest", "selenium", "pages", "components"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}


class Validator:
    def __init__(self, timeout_seconds: float = 60.0) -> None:
        self.timeout_seconds = timeout_seconds

    def validate_ir(self, ir: TestWorkflowIR) -> TestWorkflowIR:
        return TestWorkflowIR.model_validate(ir.model_dump())

    def validate_syntax(self, directory: str | Path) -> list[Path]:
        root = Path(directory)
        files = sorted(root.rglob("*.py"))
        if not files:
            raise ValidationError("Generated output contains no Python files")
        for path in files:
            try:
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except SyntaxError as exc:
                raise ValidationError(f"Invalid Python syntax in {path}: {exc}") from exc
        return files

    def validate_imports(self, files: list[Path]) -> None:
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                    if node.level:
                        raise ValidationError(
                            f"Relative imports are not permitted in generated files: {path}"
                        )
                else:
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        if node.func.id in FORBIDDEN_CALLS:
                            raise ValidationError(
                                f"Forbidden dynamic execution call {node.func.id} in {path}"
                            )
                    continue
                for name in names:
                    root_name = name.split(".", 1)[0]
                    if root_name not in ALLOWED_IMPORT_ROOTS:
                        raise ValidationError(
                            f"Unapproved import {name!r} in generated file {path}"
                        )

    def collect_tests(self, output_dir: str | Path) -> str:
        root = Path(output_dir).resolve()
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(root) + (
            os.pathsep + existing_pythonpath if existing_pythonpath else ""
        )
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        output = result.stdout + result.stderr
        if result.returncode != 0:
            raise ValidationError(f"pytest --collect-only failed:\n{output}")
        return output

    def validate(
        self,
        ir: TestWorkflowIR,
        output_dir: str | Path,
    ) -> ValidationReport:
        validated_ir = self.validate_ir(ir)
        files = self.validate_syntax(output_dir)
        self.validate_imports(files)
        collection_output = self.collect_tests(output_dir)
        return ValidationReport(
            ir_valid=True,
            syntax_valid=True,
            imports_valid=True,
            collected=True,
            collection_output=collection_output,
            stage="static_validation",
            trusted_for_execution=False,
        )
