from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.models.ir import IRLocator, TestWorkflowIR


class CompilationError(RuntimeError):
    pass


def _snake_case(value: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", value)
    slug = "_".join(word.lower() for word in words)
    if not slug:
        raise CompilationError("Workflow test_name must contain alphanumeric characters")
    if slug[0].isdigit():
        slug = f"test_{slug}"
    return slug


def _module_name(class_name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", class_name).lower()


def _by_constant(locator_type: str) -> str:
    return {
        "xpath": "XPATH",
        "css": "CSS_SELECTOR",
        "id": "ID",
        "name": "NAME",
    }[locator_type]


class Compiler:
    def __init__(self, templates_dir: str | Path | None = None) -> None:
        project_root = Path(__file__).resolve().parents[2]
        self.templates_dir = Path(templates_dir or project_root / "templates")
        self.environment = Environment(
            loader=FileSystemLoader(self.templates_dir),
            undefined=StrictUndefined,
            autoescape=False,
            keep_trailing_newline=True,
        )
        self.environment.filters["pyrepr"] = repr

    def render(self, ir: TestWorkflowIR, output_dir: str | Path) -> list[Path]:
        workflow = TestWorkflowIR.model_validate(ir.model_dump())
        output = Path(output_dir).resolve()
        output.mkdir(parents=True, exist_ok=True)
        pages_dir = output / "pages"
        components_dir = output / "components"
        tests_dir = output / "tests"
        for directory in (pages_dir, components_dir, tests_dir):
            directory.mkdir(parents=True, exist_ok=True)

        pages: list[dict[str, Any]] = []
        for page_name in workflow.pages:
            page_locators = [
                self._locator_view(locator)
                for locator in workflow.locators
                if locator.page == page_name
            ]
            pages.append({
                "class_name": page_name,
                "module_name": _module_name(page_name),
                "locators": page_locators,
            })

        components: list[dict[str, Any]] = []
        for component_name in workflow.components:
            component_locators = [
                self._locator_view(locator)
                for locator in workflow.locators
                if locator.component == component_name
            ]
            components.append({
                "class_name": component_name,
                "module_name": _module_name(component_name),
                "locators": component_locators,
            })

        written: list[Path] = []
        for page in pages:
            path = pages_dir / f"{page['module_name']}.py"
            path.write_text(
                self.environment.get_template("page_object.j2").render(page=page),
                encoding="utf-8",
            )
            written.append(path)
        for component in components:
            path = components_dir / f"{component['module_name']}.py"
            path.write_text(
                self.environment.get_template("component.j2").render(component=component),
                encoding="utf-8",
            )
            written.append(path)

        (pages_dir / "__init__.py").write_text("", encoding="utf-8")
        (components_dir / "__init__.py").write_text("", encoding="utf-8")
        written.extend([pages_dir / "__init__.py", components_dir / "__init__.py"])

        conftest = output / "conftest.py"
        conftest.write_text(
            self.environment.get_template("conftest.j2").render(),
            encoding="utf-8",
        )
        written.append(conftest)

        steps = [step.model_dump() for step in workflow.steps]
        assertions = [assertion.model_dump() for assertion in workflow.assertions]
        last_step_index_by_page = {
            step["page"]: index for index, step in enumerate(steps)
        }
        assertions_before_step: dict[int, list[dict[str, Any]]] = {}
        end_assertions: list[dict[str, Any]] = []
        for assertion in assertions:
            page_last_step = last_step_index_by_page.get(assertion["page"])
            if (
                page_last_step is not None
                and page_last_step < len(steps) - 1
            ):
                assertions_before_step.setdefault(
                    page_last_step,
                    [],
                ).append(assertion)
            else:
                end_assertions.append(assertion)

        test_context = {
            "test_name": _snake_case(workflow.test_name),
            "start_url": workflow.start_url,
            "pages": pages,
            "components": components,
            "scheduled_steps": [
                {
                    "step": step,
                    "before_assertions": assertions_before_step.get(index, []),
                }
                for index, step in enumerate(steps)
            ],
            "assertions": end_assertions,
        }
        test_path = tests_dir / f"test_{test_context['test_name']}.py"
        test_path.write_text(
            self.environment.get_template("test_script.j2").render(**test_context),
            encoding="utf-8",
        )
        written.append(test_path)

        ir_path = output / "workflow_ir.json"
        ir_path.write_text(
            workflow.model_dump_json(indent=2),
            encoding="utf-8",
        )
        written.append(ir_path)
        return written

    @staticmethod
    def _locator_view(locator: IRLocator) -> dict[str, Any]:
        return {
            "locator_ref": locator.locator_ref,
            "by_constant": _by_constant(locator.type),
            "value": locator.value,
            "context_chain": [
                {
                    "type": hop.type,
                    "by_constant": _by_constant(hop.strategy),
                    "value": hop.locator,
                }
                for hop in locator.context_chain
            ],
        }


def compile_workflow(
    ir: TestWorkflowIR,
    output_dir: str | Path,
) -> list[Path]:
    return Compiler().render(ir, output_dir)
