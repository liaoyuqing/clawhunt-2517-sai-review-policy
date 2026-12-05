"""判定函数 resolve_review_level：把 (task_type, output, context) 变成 L1/L2/L3。

判定顺序（需求给定的语义）
--------------------------
1. 算出 signals（价格规则、权益发布状态等外部事实在这里被压成布尔）
2. 取该 task_type 下 **enabled=true** 的策略行，按 priority 从高到低排序
   （同 priority 时按级别从重到轻、再按 code 字典序 —— 保证结果与行顺序无关）
3. 逐行求值 condition_json，第一条命中即返回它的级别
4. 一条都没命中：回落到该 task_type 的基线行级别；基线行缺失或停用则回落到
   代码内 DEFAULT_LEVEL；task_type 认不出则回落到 L3

第 4 步是"任何情况下都不能返回免复核"的实现位置：函数结尾的三条 return 全部
产出 ReviewLevel 枚举成员，函数签名也不允许 None——没有可返回"免复核"的出口。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from app.policy.conditions import Condition, build_scope, evaluate, parse_condition
from app.policy.defaults import (
    DEFAULT_LEVEL,
    DEFAULT_POLICY_ROWS,
    UNKNOWN_TASK_TYPE_LEVEL,
)
from app.policy.enums import (
    LEVEL_RANK,
    ReviewLevel,
    TaskType,
    as_review_level,
    as_task_type,
)
from app.policy.signals import PriceRuleProvider, derive_signals


@dataclass(frozen=True, slots=True)
class PolicyRow:
    """判定函数眼里的策略行。与 ORM 模型解耦，便于纯函数测试。"""

    id: str
    code: str
    task_type: str
    level: str
    priority: int = 0
    condition_json: Any = None
    enabled: bool = True
    org_id: str | None = None

    @classmethod
    def from_any(cls, row: Any) -> "PolicyRow":
        if isinstance(row, cls):
            return row
        if isinstance(row, Mapping):
            get = row.get
        else:  # ORM 对象
            def get(key: str, default: Any = None) -> Any:
                return getattr(row, key, default)

        condition = get("condition_json", None)
        return cls(
            id=str(get("id", "") or ""),
            code=str(get("code", "") or ""),
            task_type=str(get("task_type", "") or ""),
            level=str(get("level", "") or ""),
            priority=int(get("priority", 0) or 0),
            condition_json=condition,
            enabled=bool(get("enabled", True)),
            org_id=str(get("org_id", "") or "") or None,
        )


@dataclass(frozen=True, slots=True)
class Resolution:
    """判定结果。level 恒为 L1/L2/L3；其余字段用于审计与排障。"""

    level: ReviewLevel
    task_type: str
    matched_policy_code: str | None
    reason: str
    fallback_used: bool
    signals: dict[str, Any] = field(default_factory=dict)


def _coerce_rows(policies: Iterable[Any] | None) -> list[PolicyRow]:
    if policies is None:
        return [PolicyRow.from_any(row) for row in DEFAULT_POLICY_ROWS]
    return [PolicyRow.from_any(row) for row in policies]


def _sort_key(row: PolicyRow) -> tuple[int, int, str]:
    level = as_review_level(row.level)
    rank = LEVEL_RANK[level] if level else 0
    # priority 高→低；同级取重级别优先；再按 code 稳定排序
    return (-row.priority, -rank, row.code)


def _baseline_level(rows: Sequence[PolicyRow], task_type: TaskType) -> ReviewLevel | None:
    """该类型的基线级别：只看 enabled 的无条件行（priority 最小那条优先）。"""
    candidates = [
        row
        for row in rows
        if row.enabled
        and row.task_type == task_type.value
        and row.condition_json in (None, {})
        and as_review_level(row.level) is not None
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda r: (r.priority, r.code))
    return as_review_level(candidates[0].level)


def resolve_review_level_detail(
    task_type: str | TaskType,
    output: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    policies: Iterable[Any] | None = None,
    price_rules: PriceRuleProvider | None = None,
    published_benefit_ids: Iterable[str] | None = None,
) -> Resolution:
    """带排障信息的判定：返回级别 + 命中哪条策略 + 为何回落。"""
    raw_type = task_type.value if isinstance(task_type, TaskType) else str(task_type or "")
    ttype = as_task_type(task_type)

    # task_type 认不出：不猜、不回空，直接落到最重一档
    if ttype is None:
        return Resolution(
            level=UNKNOWN_TASK_TYPE_LEVEL,
            task_type=raw_type,
            matched_policy_code=None,
            reason=f"task_type {raw_type!r} 不在七类招商 AI 产出内，按 L3 兜底",
            fallback_used=True,
            signals={},
        )

    rows = _coerce_rows(policies)
    out_map = dict(output or {})
    ctx_map = dict(context or {})
    sig = derive_signals(
        ttype.value,
        out_map,
        ctx_map,
        price_rules=price_rules,
        published_benefit_ids=set(published_benefit_ids) if published_benefit_ids is not None else None,
    )
    scope = build_scope(output=out_map, context=ctx_map, signals=sig, task_type=ttype.value)

    scoped = sorted((row for row in rows if row.task_type == ttype.value), key=_sort_key)
    for row in scoped:
        if not row.enabled:
            continue
        level = as_review_level(row.level)
        if level is None:
            # 行本身坏了（级别拼错/被脏数据写坏）：跳过，绝不把坏值传出去
            continue
        try:
            cond: Condition = parse_condition(row.condition_json)
        except Exception:
            continue
        if evaluate(cond, scope):
            return Resolution(
                level=level,
                task_type=ttype.value,
                matched_policy_code=row.code,
                reason=f"命中策略 {row.code}（priority={row.priority}）",
                fallback_used=False,
                signals=sig,
            )

    baseline = _baseline_level(rows, ttype)
    if baseline is not None:
        return Resolution(
            level=baseline,
            task_type=ttype.value,
            matched_policy_code=None,
            reason=f"无策略命中，回落 {ttype.value} 基线级别 {baseline.value}",
            fallback_used=True,
            signals=sig,
        )

    level = DEFAULT_LEVEL.get(ttype, UNKNOWN_TASK_TYPE_LEVEL)
    return Resolution(
        level=level,
        task_type=ttype.value,
        matched_policy_code=None,
        reason=f"无策略命中且基线行不可用，回落内置默认级别 {level.value}",
        fallback_used=True,
        signals=sig,
    )


def resolve_review_level(
    task_type: str | TaskType,
    output: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    policies: Iterable[Any] | None = None,
    price_rules: PriceRuleProvider | None = None,
    published_benefit_ids: Iterable[str] | None = None,
) -> ReviewLevel:
    """需求约定的入口：给定任务类型与产出，返回 L1 / L2 / L3。

    返回类型是 ReviewLevel（str 枚举），永远不是 None、空串或"免复核"；
    调用方可以直接 do x.value 或与 "L3" 比较。
    """
    return resolve_review_level_detail(
        task_type,
        output,
        context,
        policies=policies,
        price_rules=price_rules,
        published_benefit_ids=published_benefit_ids,
    ).level


__all__ = [
    "PolicyRow",
    "Resolution",
    "resolve_review_level",
    "resolve_review_level_detail",
]
