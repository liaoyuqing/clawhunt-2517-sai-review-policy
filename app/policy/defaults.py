"""默认策略：级别映射、种子行、幂等主键。

这里既是**种子数据的唯一来源**，也是判定函数在策略表不可用时的兜底。
两处共用一份常量，测试会断言"库里种出来的行 == 本文件的行"，
避免代码与数据各说一套。

默认级别
--------
L1 业务员本人确认：lead_enrich、lead_assess、lead_dedup、visit_minutes
L2 招商主管复核：lead_assign、quote_draft、proposal_draft
L3 招商主管加财务双人：命中特批折扣 / 非标付款条款 / 引用未发布权益时

L3 不是一个 task_type 的默认级别，而是由条件命中抬上去的档位——
quote_draft 与 proposal_draft 的默认是 L2，条件行才把它们推到 L3。
"""

from __future__ import annotations

import uuid
from typing import Any

from app.policy.enums import ReviewLevel, TaskType

# 命名空间固定，保证同一台机器/任何环境算出同一个 id，种子可重复执行。
POLICY_NAMESPACE = uuid.UUID("6f0b2f4e-2f1a-4d6a-9a3e-1c2b3d4e5f60")

DEFAULT_ORG_ID = "00000000-0000-0000-0000-0000000000a1"
DEFAULT_SITE_ID = "00000000-0000-0000-0000-0000000000b1"

#: 七种 task_type 的默认复核级别。判定函数最终一定要落到其中一档。
DEFAULT_LEVEL: dict[TaskType, ReviewLevel] = {
    TaskType.LEAD_ENRICH: ReviewLevel.L1,
    TaskType.LEAD_ASSESS: ReviewLevel.L1,
    TaskType.LEAD_DEDUP: ReviewLevel.L1,
    TaskType.VISIT_MINUTES: ReviewLevel.L1,
    TaskType.LEAD_ASSIGN: ReviewLevel.L2,
    TaskType.QUOTE_DRAFT: ReviewLevel.L2,
    TaskType.PROPOSAL_DRAFT: ReviewLevel.L2,
}

#: 认不出的 task_type 的兜底级别。取最重一档：宁可多一道复核，也不能漏审。
UNKNOWN_TASK_TYPE_LEVEL = ReviewLevel.L3


def policy_id(org_id: str, code: str) -> uuid.UUID:
    """策略行的确定性主键：同一 org 下同一 code 永远得到同一个 UUID。"""
    return uuid.uuid5(POLICY_NAMESPACE, f"{org_id}:{code}")


def _row(
    code: str,
    task_type: TaskType,
    level: ReviewLevel,
    priority: int,
    condition: dict[str, Any] | None,
    note: str,
) -> dict[str, Any]:
    return {
        "id": policy_id(DEFAULT_ORG_ID, code),
        "org_id": DEFAULT_ORG_ID,
        "site_id": DEFAULT_SITE_ID,
        "code": code,
        "task_type": task_type.value,
        "level": level.value,
        "priority": priority,
        "condition_json": condition,
        "enabled": True,
        "note": note,
        "created_by": "seed",
    }


#: 种子行。priority 0 = 该类型的基线行（condition 为空，只作回落依据与展示）。
#: 条件行 priority 越高越先匹配；命中即返回，不再看后面的行。
DEFAULT_POLICY_ROWS: tuple[dict[str, Any], ...] = (
    # ---- 基线行：七个类型各一条，等价于 DEFAULT_LEVEL ----
    _row("lead_enrich.default", TaskType.LEAD_ENRICH, ReviewLevel.L1, 0, None,
         "线索补全默认由业务员本人确认"),
    _row("lead_assess.default", TaskType.LEAD_ASSESS, ReviewLevel.L1, 0, None,
         "线索评估默认由业务员本人确认"),
    _row("lead_dedup.default", TaskType.LEAD_DEDUP, ReviewLevel.L1, 0, None,
         "去重建议默认由业务员本人确认"),
    _row("visit_minutes.default", TaskType.VISIT_MINUTES, ReviewLevel.L1, 0, None,
         "拜访纪要默认由业务员本人确认"),
    _row("lead_assign.default", TaskType.LEAD_ASSIGN, ReviewLevel.L2, 0, None,
         "线索分配默认由招商主管复核"),
    _row("quote_draft.default", TaskType.QUOTE_DRAFT, ReviewLevel.L2, 0, None,
         "报价草稿默认由招商主管复核"),
    _row("proposal_draft.default", TaskType.PROPOSAL_DRAFT, ReviewLevel.L2, 0, None,
         "方案书草稿默认由招商主管复核"),

    # ---- 条件行：L3 双人复核的三类触发条件 ----
    _row(
        "quote_draft.discount_over_limit",
        TaskType.QUOTE_DRAFT,
        ReviewLevel.L3,
        200,
        {"op": "eq", "field": "signals.quote_discount_over_limit", "value": True},
        "折扣率超出价格规则表允许上限（eq 算子，信号由价格规则表推导）",
    ),
    _row(
        "quote_draft.discount_rate_gt",
        TaskType.QUOTE_DRAFT,
        ReviewLevel.L3,
        190,
        {"op": "gt", "field": "output.discount_rate", "value": 0.15},
        "草稿自带折扣率且高于硬上限 15%（gt 算子，不依赖信号层）",
    ),
    _row(
        "quote_draft.nonstandard_payment_terms",
        TaskType.QUOTE_DRAFT,
        ReviewLevel.L3,
        180,
        {"op": "in", "field": "output.payment_terms",
         "value": ["milestone", "net_60", "deposit_only", "custom"]},
        "非标付款条款（in 算子，命中枚举即抬到 L3）",
    ),
    _row(
        "proposal_draft.unpublished_benefit",
        TaskType.PROPOSAL_DRAFT,
        ReviewLevel.L3,
        200,
        {"op": "eq", "field": "signals.proposal_unpublished_benefit", "value": True},
        "方案书引用未发布的会员权益（信号由权益发布状态推导）",
    ),

    # ---- 条件行：少量把 L1 抬到 L2 的情形 ----
    _row(
        "lead_enrich.low_confidence",
        TaskType.LEAD_ENRICH,
        ReviewLevel.L2,
        100,
        {"op": "eq", "field": "output.confidence", "value": "low"},
        "补全结果置信度低，交主管复核",
    ),
    _row(
        "visit_minutes.missing_summary",
        TaskType.VISIT_MINUTES,
        ReviewLevel.L2,
        100,
        {"op": "exists", "field": "output.summary_text", "value": False},
        "纪要缺摘要字段（exists 算子取 false 表示「不存在即命中」）",
    ),
    _row(
        "lead_assign.cross_site",
        TaskType.LEAD_ASSIGN,
        ReviewLevel.L2,
        100,
        {"op": "in", "field": "context.assign_scope", "value": ["cross_site", "group"]},
        "跨园区/集团范围分配，主管复核",
    ),
)


def rows_by_code() -> dict[str, dict[str, Any]]:
    return {row["code"]: row for row in DEFAULT_POLICY_ROWS}
