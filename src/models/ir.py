from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class IRStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: int = Field(ge=1)
    page: str = Field(min_length=1)
    component: str | None = None
    action: Literal["click", "fill", "select"]
    locator_ref: str = Field(min_length=1)
    value_ref: str | None = None
    value: str | None = None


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


class IRLocator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator_ref: str = Field(min_length=1)
    page: str = Field(min_length=1)
    component: str | None = None
    type: Literal["xpath", "css", "id", "name"]
    value: str = Field(min_length=1)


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
