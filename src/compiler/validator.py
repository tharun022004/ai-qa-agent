from __future__ import annotations

import ast
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from src.models.ir import TestWorkflowIR


class ValidationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ValidationReport:
    ir_valid: bool
    syntax_valid: bool
    imports_valid: bool
    collected: bool
    collection_output: str = ""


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
        )
