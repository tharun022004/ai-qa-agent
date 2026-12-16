import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class ContextHop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["iframe", "shadow"]
    locator: str = Field(min_length=1)
    strategy: Literal["css", "xpath"]

    @model_validator(mode="after")
    def validate_shadow_css_only(self) -> "ContextHop":
        if self.type == "shadow" and self.strategy != "css":
            raise ValueError("Shadow DOM ContextHop must use strategy='css'")
        return self


def validate_context_chain_locators(
    context_chain: list[ContextHop],
    target_type: str | None = None,
) -> None:
    seen_shadow = False
    for hop in context_chain:
        if hop.type == "shadow":
            seen_shadow = True
            if hop.strategy != "css":
                raise ValueError("Shadow DOM ContextHop must use strategy='css'")
        elif hop.type == "iframe" and seen_shadow and hop.strategy != "css":
            raise ValueError(
                "An iframe ContextHop nested inside a Shadow DOM must use strategy='css'"
            )
    if seen_shadow and target_type is not None and target_type != "css":
        raise ValueError(
            "Target locator inside a Shadow DOM context must use type='css'"
        )


class IRStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: int = Field(ge=1)
    page: str = Field(min_length=1)
    component: str | None = None
    action: Literal["click", "fill", "select"]
    locator_ref: str = Field(min_length=1)
    value_ref: str | None = None
    value: str | None = None
    context_chain: list[ContextHop] = Field(default_factory=list)


class IRAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: int = Field(ge=1)
    page: str = Field(min_length=1)
    component: str | None = None
    cmd: Literal[
        "assert_visible",
        "assert_text",
        "assert_url",
        "assert_attribute",
        "assert_count",
        "assert_value",
    ]
    locator_ref: str | None = None
    attribute: str | None = None
    operator: Literal["equals", "contains", "gte", "lte", "regex", "not_visible"]
    expected: str | int | float
    context_chain: list[ContextHop] = Field(default_factory=list)


class IRLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator_ref: str = Field(min_length=1)
    page: str = Field(min_length=1)
    component: str | None = None
    type: Literal["xpath", "css", "id", "name"]
    value: str = Field(min_length=1)
    context_chain: list[ContextHop] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_context_chain(self) -> "IRLocator":
        validate_context_chain_locators(self.context_chain, self.type)
        return self


class IRReusedFlow(BaseModel):
    """Compile-time verified flow metadata binding (not executable Java substitution)."""

    model_config = ConfigDict(extra="forbid")

    flow_id: str = Field(min_length=1)
    fqcn: str = Field(min_length=1)
    module_root: str = ""
    source_root: str = ""
    method_name: str = Field(min_length=1)
    signature: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    source_sha256: str
    preconditions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)
    required_auth_state: str = ""
    binding_mode: Literal["compile_time_metadata"] = "compile_time_metadata"
    executable: Literal[False] = False

    @field_validator("source_sha256")
    @classmethod
    def check_source_sha256(cls, value: str) -> str:
        if not isinstance(value, str) or not _SHA256_HEX_RE.fullmatch(value):
            raise ValueError("source_sha256 must be a 64-character lowercase hex SHA-256 digest")
        return value


class TestWorkflowIR(BaseModel):
    model_config = ConfigDict(extra="forbid")
    __test__ = False

    test_name: str = Field(min_length=1)
    start_url: str = Field(min_length=1)
    preconditions: list[str] = Field(default_factory=list)
    teardown: list[str] = Field(default_factory=list)
    pages: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    locators: list[IRLocator] = Field(default_factory=list)
    steps: list[IRStep] = Field(default_factory=list)
    assertions: list[IRAssertion] = Field(default_factory=list)
    environment_secret_refs: list[str] = Field(default_factory=list)
    reused_flows: list[IRReusedFlow] = Field(default_factory=list)
