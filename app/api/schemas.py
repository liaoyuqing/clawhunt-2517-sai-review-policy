"""接口出入参模型。

写接口的入参只允许改四个字段：level / condition_json / enabled / priority。
task_type 与 code 是策略语义的一部分，改它们等于换一条规则——
那种变更应该新建策略行，所以不出现在 PUT 的可改集合里。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.policy.conditions import ConditionError, parse_condition


class PolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    org_id: str
    site_id: str | None = None
    task_type: str
    level: str
    condition_json: Any | None = None
    enabled: bool
    priority: int
    note: str | None = None
    version: int = 1


class PolicyListOut(BaseModel):
    items: list[PolicyOut]
    total: int
    defaults: dict[str, str] = Field(
        default_factory=dict, description="七种 task_type 的内置默认级别，便于前端展示"
    )


class PolicyUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal["L1", "L2", "L3"] | None = None
    condition_json: Any | None = None
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0, le=10_000)
    note: str | None = None

    @field_validator("condition_json")
    @classmethod
    def _check_condition(cls, value: Any) -> Any:
        if value is None:
            return None
        try:
            parse_condition(value)
        except ConditionError as exc:
            raise ValueError(str(exc)) from exc
        return value

    def changes(self) -> dict[str, Any]:
        return self.model_dump(exclude_unset=True, exclude_none=False)


class PolicyUpdateOut(BaseModel):
    policy: PolicyOut
    audit_id: str
    changed_fields: list[str]


class ResolveIn(BaseModel):
    task_type: str
    output: dict[str, Any] = Field(default_factory=dict)
    context: dict[str, Any] = Field(default_factory=dict)


class ResolveOut(BaseModel):
    level: str
    task_type: str
    matched_policy_code: str | None = None
    reason: str
    fallback_used: bool
    signals: dict[str, Any] = Field(default_factory=dict)
