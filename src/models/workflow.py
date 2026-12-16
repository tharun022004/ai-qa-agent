import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECRET_TEMPLATE_PATTERN = re.compile(r"\{\{[^{}]+\}\}")


class AllowedMutation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: str = Field(min_length=1, max_length=64)
    resource_type: str = Field(min_length=1, max_length=64)
    permitted_scope: str = Field(default="*", min_length=1, max_length=256)
    approval_required: bool = False

    @field_validator("operation", "resource_type", "permitted_scope")
    @classmethod
    def reject_secret_templates_in_mutation(cls, value: str) -> str:
        if SECRET_TEMPLATE_PATTERN.search(value):
            raise ValueError("raw secret templates are not allowed")
        return value.strip()


class WorkflowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    test_name: str = Field(min_length=1)
    start_url: str = Field(min_length=1)
    steps: list[str] = Field(min_length=1)
    value_refs: list[str] = Field(default_factory=list)
    expected_assertions: list[str] = Field(default_factory=list)
    allowed_mutations: list[AllowedMutation] = Field(default_factory=list)

    @field_validator("start_url")
    @classmethod
    def validate_start_url(cls, value: str) -> str:
        if not re.match(r"^https?://", value, re.IGNORECASE):
            raise ValueError("start_url must be an http or https URL")
        return value

    @field_validator("value_refs")
    @classmethod
    def validate_value_refs(cls, value_refs: list[str]) -> list[str]:
        for ref in value_refs:
            if not ENV_NAME_PATTERN.fullmatch(ref):
                raise ValueError("value_refs must be environment variable names")
            if SECRET_TEMPLATE_PATTERN.search(ref):
                raise ValueError("raw secret templates are not allowed")
        return value_refs

    @field_validator("steps", "expected_assertions")
    @classmethod
    def reject_raw_secret_templates(cls, values: list[str]) -> list[str]:
        for value in values:
            if SECRET_TEMPLATE_PATTERN.search(value):
                raise ValueError("raw secret templates are not allowed")
        return values
