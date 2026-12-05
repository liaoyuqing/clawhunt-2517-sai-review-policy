"""从 output / context 推导条件所需的布尔信号。

为什么要有这一层
----------------
"折扣率超上限" 不是 output 里的一个字段，而是 output.discount_rate 与
价格规则表允许上限比较的结果。把比较放在策略条件里，就得让 condition_json
表达两个字段相减——那会让条件语言变得图灵完备、也没法审计。
所以：信号在判定前算好放进 signals 层，condition_json 只做 eq 比较。

价格规则表属于相邻工单（价格/报价规则），本单用可替换的本地桩：
真实接入时把 PriceRuleProvider 换成查表实现即可，接口签名不变。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol


@dataclass(frozen=True, slots=True)
class PriceRule:
    """价格规则表的一行（桩）：某会员等级允许的最大折扣率（小数）。"""

    tier: str
    max_discount_rate: float


class PriceRuleProvider(Protocol):
    def max_discount_rate(self, tier: str) -> float:
        """返回该等级允许的最大折扣率；未知等级返回 0（不给任何折扣空间）。"""
        ...


class StubPriceRuleProvider:
    """本地价格规则桩。数值全部虚构，仅用于判定逻辑联调。"""

    _RULES: dict[str, float] = {
        "standard": 0.05,
        "silver": 0.08,
        "gold": 0.12,
        "platinum": 0.15,
    }

    def max_discount_rate(self, tier: str) -> float:
        return self._RULES.get(str(tier or "").strip().lower(), 0.0)


DEFAULT_PRICE_RULES: PriceRuleProvider = StubPriceRuleProvider()

#: 全局硬上限：任何等级都不允许超过 15%，用于 gt 条件行。
ABSOLUTE_MAX_DISCOUNT_RATE = 0.15

#: 视为非标的付款条款枚举（与销售合同模板工单保持一致）。
NONSTANDARD_PAYMENT_TERMS = frozenset({"milestone", "net_60", "deposit_only", "custom"})


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def derive_signals(
    task_type: str,
    output: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    price_rules: PriceRuleProvider | None = None,
    published_benefit_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """算出判定所需信号。缺字段时给出"不触发"的保守值。"""
    out = dict(output or {})
    ctx = dict(context or {})
    rules = price_rules or DEFAULT_PRICE_RULES
    signals: dict[str, Any] = {}

    # ---- 折扣 ----
    rate = _num(out.get("discount_rate"))
    if rate is None:
        rate = _num(ctx.get("discount_rate"))
    tier = str(out.get("membership_tier") or ctx.get("membership_tier") or "standard")
    allowed = rules.max_discount_rate(tier)
    if rate is None:
        over = False
    else:
        over = rate - max(allowed, 0.0) > 1e-9
    # 调用方也可以在 context 里直接声明结论（上游算过、本单不重复算）
    declared = ctx.get("quote_discount_over_limit")
    if isinstance(declared, bool):
        over = over or declared
    signals["quote_discount_over_limit"] = over
    signals["quote_discount_rate"] = rate
    signals["quote_discount_allowed_rate"] = allowed
    signals["quote_membership_tier"] = tier
    signals["quote_discount_over_absolute_max"] = (
        rate is not None and rate - ABSOLUTE_MAX_DISCOUNT_RATE > 1e-9
    )

    # ---- 付款条款 ----
    terms = out.get("payment_terms") or ctx.get("payment_terms")
    signals["payment_terms"] = terms
    signals["payment_terms_standard"] = (
        str(terms).strip().lower() not in NONSTANDARD_PAYMENT_TERMS if terms else True
    )

    # ---- 方案书引用的会员权益 ----
    refs = out.get("benefit_refs")
    if not isinstance(refs, (list, tuple)):
        refs = ctx.get("benefit_refs") if isinstance(ctx.get("benefit_refs"), (list, tuple)) else []
    benefit_ids = [str(item) for item in refs]
    if published_benefit_ids is None:
        published = ctx.get("published_benefit_ids")
        published_set = {str(item) for item in published} if isinstance(published, (list, tuple, set)) else None
    else:
        published_set = {str(item) for item in published_benefit_ids}
    if published_set is None:
        # 没有发布清单可查：任何引用都按"可能未发布"处理，fail-closed
        unpublished = [item for item in benefit_ids]
    else:
        unpublished = [item for item in benefit_ids if item not in published_set]
    signals["proposal_benefit_refs"] = benefit_ids
    signals["proposal_unpublished_benefit"] = bool(unpublished)
    signals["proposal_unpublished_benefit_ids"] = unpublished

    signals["task_type"] = task_type
    return signals
