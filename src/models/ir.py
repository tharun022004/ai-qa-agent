from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
