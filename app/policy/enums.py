"""任务类型与复核级别枚举。

七个 task_type 是需求给定的封闭集合；ReviewLevel 只有 L1/L2/L3 三档。
任何对外出口（判定函数、接口响应、审计）都只能产出这三档之一，
因为 "免复核" 在本系统里不是一个可表达的值——没有对应的枚举成员。
"""

from __future__ import annotations

from enum import Enum


class TaskType(str, Enum):
    """招商 AI 的七类产出。值同时是数据库里 task_type 列的取值。"""

    LEAD_ENRICH = "lead_enrich"
    LEAD_ASSESS = "lead_assess"
    LEAD_DEDUP = "lead_dedup"
    VISIT_MINUTES = "visit_minutes"
    LEAD_ASSIGN = "lead_assign"
    QUOTE_DRAFT = "quote_draft"
    PROPOSAL_DRAFT = "proposal_draft"


class ReviewLevel(str, Enum):
    """复核级别。L1 业务员本人、L2 招商主管、L3 招商主管加财务双人。"""

    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


# 级别强弱序：数值越大，复核越重。用于同优先级策略的确定性排序。
LEVEL_RANK: dict[ReviewLevel, int] = {
    ReviewLevel.L1: 1,
    ReviewLevel.L2: 2,
    ReviewLevel.L3: 3,
}

ALL_TASK_TYPES: tuple[TaskType, ...] = tuple(TaskType)
ALL_LEVELS: tuple[ReviewLevel, ...] = tuple(ReviewLevel)


class UnknownTaskTypeError(ValueError):
    """task_type 不在七个已知类型里。

    注意：判定函数**不会**把它抛给调用方当作 "无需复核" 的理由；
    只有解析策略条件这类内部辅助才会用到。判定函数走 L3 兜底。
    """

    def __init__(self, raw: object) -> None:
        self.raw = raw
        super().__init__(f"unknown task_type: {raw!r}")


def as_task_type(raw: object) -> TaskType | None:
    """把入参收敛成 TaskType，认不出就返回 None（不抛）。"""
    if isinstance(raw, TaskType):
        return raw
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower()
    if not key:
        return None
    try:
        return TaskType(key)
    except ValueError:
        return None


def as_review_level(raw: object) -> ReviewLevel | None:
    """把入参收敛成 ReviewLevel，认不出就返回 None（不抛）。"""
    if isinstance(raw, ReviewLevel):
        return raw
    if not isinstance(raw, str):
        return None
    key = raw.strip().upper()
    try:
        return ReviewLevel(key)
    except ValueError:
        return None
