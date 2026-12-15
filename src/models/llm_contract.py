import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator


SNAPSHOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECRET_TEMPLATE_PATTERN = re.compile(r"\{\{[^{}]+\}\}")


class StrictBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedStatus(str):
    pass


class ClickAction(StrictBaseModel):
    cmd: Literal["click"]
    id: int = Field(ge=0)


class FillAction(StrictBaseModel):
    cmd: Literal["fill"]
    id: int = Field(ge=0)
    value_ref: str = Field(pattern=ENV_NAME_PATTERN.pattern)

    @model_validator(mode="after")
    def validate_value_ref(self) -> "FillAction":
        if not ENV_NAME_PATTERN.fullmatch(self.value_ref):
            raise ValueError("value_ref must be an environment variable name")
        return self


class SelectAction(StrictBaseModel):
    cmd: Literal["select"]
    id: int = Field(ge=0)
    value_ref: str | None = Field(default=None, pattern=ENV_NAME_PATTERN.pattern)
    value: str | None = None

    @model_validator(mode="after")
    def validate_selection(self) -> "SelectAction":
        if (self.value_ref is None) == (self.value is None):
            raise ValueError("select requires exactly one of value_ref or value")
        if self.value_ref is not None and not ENV_NAME_PATTERN.fullmatch(self.value_ref):
            raise ValueError("value_ref must be an environment variable name")
        return self


class AssertVisibleAction(StrictBaseModel):
    cmd: Literal["assert_visible"]
    id: int = Field(ge=0)
    operator: Literal["not_visible"] | None = None


class AssertTextAction(StrictBaseModel):
    cmd: Literal["assert_text"]
    id: int = Field(ge=0)
    operator: Literal["equals", "contains", "regex"]
    expected: str


class AssertUrlAction(StrictBaseModel):
    cmd: Literal["assert_url"]
    operator: Literal["equals", "contains", "regex"]
    expected: str


class AssertAttributeAction(StrictBaseModel):
    cmd: Literal["assert_attribute"]
    id: int = Field(ge=0)
    attribute: str = Field(min_length=1)
    operator: Literal["equals", "contains", "regex"]
    expected: str


class AssertCountAction(StrictBaseModel):
    cmd: Literal["assert_count"]
    id: int = Field(ge=0)
    operator: Literal["equals", "gte", "lte"]
    expected: int = Field(ge=0)


class AssertValueAction(StrictBaseModel):
    cmd: Literal["assert_value"]
    id: int = Field(ge=0)
    operator: Literal["equals", "contains", "regex"]
    expected: str


InteractionAction = Annotated[
    Union[ClickAction, FillAction, SelectAction],
    Field(discriminator="cmd"),
]

AssertionAction = Annotated[
    Union[
        AssertVisibleAction,
        AssertTextAction,
        AssertUrlAction,
        AssertAttributeAction,
        AssertCountAction,
        AssertValueAction,
    ],
    Field(discriminator="cmd"),
]

LLMAction = Annotated[
    Union[
        ClickAction,
        FillAction,
        SelectAction,
        AssertVisibleAction,
        AssertTextAction,
        AssertUrlAction,
        AssertAttributeAction,
        AssertCountAction,
        AssertValueAction,
    ],
    Field(discriminator="cmd"),
]


class LLMResponse(StrictBaseModel):
    snapshot_id: str = Field(min_length=1)
    proposed_status: Literal["CONTINUE", "PROPOSE_DONE", "FAIL", "NEED_HUMAN"]
    actions: list[LLMAction] = Field(default_factory=list)
    assertions: list[AssertionAction] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def reject_untrusted_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            if "snapshot_id" not in data:
                raise ValueError("snapshot_id is required")
            snapshot_id = data["snapshot_id"]
            if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id):
                raise ValueError("snapshot_id must contain only letters, digits, underscores, or hyphens")

            def inspect(value: object) -> None:
                if isinstance(value, str) and SECRET_TEMPLATE_PATTERN.search(value):
                    raise ValueError("raw secret templates are not allowed")
                if isinstance(value, dict):
                    for nested in value.values():
                        inspect(nested)
                if isinstance(value, list):
                    for nested in value:
                        inspect(nested)

            inspect(data)
        return data

    @model_validator(mode="after")
    def validate_single_state_changing_action(self) -> "LLMResponse":
        state_changing_count = sum(
            1 for action in self.actions if action.cmd in {"click", "select"}
        )
        if state_changing_count > 1:
            raise ValueError(
                "At most one click or select action is allowed per turn"
            )
        return self
