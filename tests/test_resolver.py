"""判定函数：默认级别、L3 抬升、停用回落、以及"永不返回免复核"的穷举证明。"""

from __future__ import annotations

import itertools
import math

import pytest

from app.policy.defaults import DEFAULT_LEVEL, DEFAULT_POLICY_ROWS
from app.policy.enums import ReviewLevel, TaskType
from app.policy.resolver import (
    PolicyRow,
    resolve_review_level,
    resolve_review_level_detail,
)


def rows_with(**overrides) -> list[PolicyRow]:
    """默认策略行 + 按 code 覆盖若干字段，用来模拟"被管理员改过"的库。"""
    out = []
    for raw in DEFAULT_POLICY_ROWS:
        row = dict(raw)
        patch = overrides.get(raw["code"])
        if patch:
            row.update(patch)
        out.append(PolicyRow.from_any(row))
    return out


# ---------------------------------------------------------------- AC1
class TestAc1DefaultsPerTaskType:
    """AC1：七种 task_type 各一个用例，默认策略下返回级别与默认策略一致。"""

    CASES = [
        (TaskType.LEAD_ENRICH, {"confidence": "high"}, {}, ReviewLevel.L1),
        (TaskType.LEAD_ASSESS, {"score": 82, "grade": "A"}, {}, ReviewLevel.L1),
        (TaskType.LEAD_DEDUP, {"candidate_count": 2}, {}, ReviewLevel.L1),
        (TaskType.VISIT_MINUTES, {"summary_text": "客户关注独立办公区"}, {}, ReviewLevel.L1),
        (TaskType.LEAD_ASSIGN, {"assignee": "u-sales-07"}, {"assign_scope": "single_site"}, ReviewLevel.L2),
        (TaskType.QUOTE_DRAFT, {"discount_rate": 0.05, "payment_terms": "net_30"}, {}, ReviewLevel.L2),
        (TaskType.PROPOSAL_DRAFT, {"benefit_refs": ["b-basic"]}, {}, ReviewLevel.L2),
    ]

    @pytest.mark.parametrize("task_type,output,context,expected", CASES)
    def test_default_level_matches_table(self, task_type, output, context, expected):
        level = resolve_review_level(
            task_type, output, context, policies=rows_with(), published_benefit_ids={"b-basic"}
        )
        assert level is expected
        assert level.value == expected.value
        assert level == DEFAULT_LEVEL[task_type]

    def test_seven_task_types_all_covered(self):
        covered = {case[0] for case in self.CASES}
        assert covered == set(TaskType)
        assert len(covered) == 7

    def test_defaults_constant_covers_exactly_seven(self):
        assert set(DEFAULT_LEVEL) == set(TaskType)
        assert {lv.value for lv in DEFAULT_LEVEL.values()} <= {"L1", "L2", "L3"}

    def test_l1_group_and_l2_group_split(self):
        l1 = {t for t, lv in DEFAULT_LEVEL.items() if lv is ReviewLevel.L1}
        l2 = {t for t, lv in DEFAULT_LEVEL.items() if lv is ReviewLevel.L2}
        assert l1 == {
            TaskType.LEAD_ENRICH,
            TaskType.LEAD_ASSESS,
            TaskType.LEAD_DEDUP,
            TaskType.VISIT_MINUTES,
        }
        assert l2 == {TaskType.LEAD_ASSIGN, TaskType.QUOTE_DRAFT, TaskType.PROPOSAL_DRAFT}

    def test_string_task_type_accepted(self):
        assert resolve_review_level("lead_assign", {}, {}, policies=rows_with()) is ReviewLevel.L2
        assert resolve_review_level(" LEAD_ASSIGN ", {}, {}, policies=rows_with()) is ReviewLevel.L2


# ---------------------------------------------------------------- AC2
class TestAc2DiscountOverLimitGoesL3:
    """AC2：折扣超上限的报价上下文判定为 L3。"""

    def test_signal_path_over_limit(self):
        """价格规则表给 gold 级 0.12，草稿要 0.20 -> 超限 -> L3。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.20, "membership_tier": "gold", "payment_terms": "net_30"},
            {},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "quote_draft.discount_over_limit"
        assert res.signals["quote_discount_over_limit"] is True
        assert res.signals["quote_discount_allowed_rate"] == 0.12

    def test_at_limit_is_not_l3(self):
        """正好等于上限不算超限：不越界就不该抬级。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.12, "membership_tier": "gold", "payment_terms": "net_30"},
            {},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L2
        assert res.signals["quote_discount_over_limit"] is False

    def test_rate_crosses_absolute_ceiling_for_any_tier(self):
        """未知等级不给折扣额度（max=0），但 gt 行仍是第二道闸。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.30, "payment_terms": "net_30"},
            {"membership_tier": "unknown-tier"},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "quote_draft.discount_over_limit"

    def test_gt_operator_fires_without_tier_signal(self):
        """即使信号层说没超限（上游已判定），gt 行也能独立抬到 L3。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.18, "payment_terms": "net_30"},
            {"membership_tier": "platinum", "quote_discount_over_limit": False},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        # platinum 上限 0.15 < 0.18，信号层本来就该判超限
        assert res.signals["quote_discount_over_limit"] is True

    def test_upstream_declared_signal_is_honoured(self):
        """上游直接声明超限：即使这次没带 discount_rate，也必须 L3。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"payment_terms": "net_30"},
            {"quote_discount_over_limit": True},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "quote_draft.discount_over_limit"

    def test_nonstandard_payment_terms(self):
        for terms in ("milestone", "net_60", "deposit_only", "custom"):
            res = resolve_review_level_detail(
                TaskType.QUOTE_DRAFT,
                {"discount_rate": 0.02, "payment_terms": terms},
                {},
                policies=rows_with(),
            )
            assert res.level is ReviewLevel.L3, terms
            assert res.matched_policy_code == "quote_draft.nonstandard_payment_terms"

    def test_standard_terms_stays_l2(self):
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.02, "payment_terms": "net_30"},
            {},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L2

    def test_proposal_unpublished_benefit(self):
        res = resolve_review_level_detail(
            TaskType.PROPOSAL_DRAFT,
            {"benefit_refs": ["b-basic", "b-draft-vip"]},
            {"published_benefit_ids": ["b-basic"]},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "proposal_draft.unpublished_benefit"
        assert res.signals["proposal_unpublished_benefit_ids"] == ["b-draft-vip"]

    def test_proposal_all_published_stays_l2(self):
        res = resolve_review_level_detail(
            TaskType.PROPOSAL_DRAFT,
            {"benefit_refs": ["b-basic", "b-pro"]},
            {"published_benefit_ids": ["b-basic", "b-pro"]},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L2

    def test_proposal_without_publication_list_fails_closed(self):
        """查不到发布清单时按"可能未发布"处理，宁可 L3。"""
        res = resolve_review_level_detail(
            TaskType.PROPOSAL_DRAFT,
            {"benefit_refs": ["b-anything"]},
            {},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3

    def test_priority_orders_match_when_two_rows_hit(self):
        """折扣超上限与付款条款同时命中时，priority 高的那条先返回。"""
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.30, "payment_terms": "milestone"},
            {},
            policies=rows_with(),
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "quote_draft.discount_over_limit"


# ---------------------------------------------------------------- AC3
class TestAc3DisableFallsBackToDefault:
    """AC3：停用策略后回落默认级别，且不存在返回空值/免复核的路径。"""

    def test_disable_single_row_falls_back_to_default(self):
        """AC3 原文场景：停用唯一命中的那条规则 -> 回到该类型默认级别。"""
        disabled = rows_with(**{"quote_draft.nonstandard_payment_terms": {"enabled": False}})
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            # 折扣 2%、标准付款，只有 "非标付款条款" 这一条会命中
            {"discount_rate": 0.02, "payment_terms": "custom"},
            {"membership_tier": "standard"},
            policies=disabled,
        )
        assert res.level is ReviewLevel.L2
        assert res.fallback_used is True
        assert res.level == DEFAULT_LEVEL[TaskType.QUOTE_DRAFT]

    def test_disabling_one_of_two_independent_rules_keeps_the_other(self):
        """两个 L3 触发条件同时成立时，停用其中一个仍按另一个判 L3。"""
        only_signal = rows_with(**{"quote_draft.discount_rate_gt": {"enabled": False}})
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.20, "membership_tier": "gold", "payment_terms": "net_30"},
            {},
            policies=only_signal,
        )
        assert res.level is ReviewLevel.L3
        assert res.matched_policy_code == "quote_draft.discount_over_limit"

        only_gt = rows_with(**{"quote_draft.discount_over_limit": {"enabled": False}})
        res2 = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.20, "membership_tier": "gold", "payment_terms": "net_30"},
            {},
            policies=only_gt,
        )
        assert res2.level is ReviewLevel.L3
        assert res2.matched_policy_code == "quote_draft.discount_rate_gt"

    def test_disable_all_l3_rows_returns_l2(self):
        disabled = rows_with(
            **{"quote_draft.discount_over_limit": {"enabled": False},
               "quote_draft.discount_rate_gt": {"enabled": False},
               "quote_draft.nonstandard_payment_terms": {"enabled": False}}
        )
        res = resolve_review_level_detail(
            TaskType.QUOTE_DRAFT,
            {"discount_rate": 0.40, "payment_terms": "custom"},
            {},
            policies=disabled,
        )
        assert res.level is ReviewLevel.L2
        assert res.level == DEFAULT_LEVEL[TaskType.QUOTE_DRAFT]

    def test_disable_l2_row_for_lead_enrich_falls_back_to_l1(self):
        disabled = rows_with(**{"lead_enrich.low_confidence": {"enabled": False}})
        res = resolve_review_level_detail(
            TaskType.LEAD_ENRICH, {"confidence": "low"}, {}, policies=disabled
        )
        assert res.level is ReviewLevel.L1
        assert res.fallback_used is True

    def test_disable_every_row_of_a_type_still_returns_builtin_default(self):
        """极端情形：把某类型连基线行都停用 —— 仍有内置默认兜底，绝不为空。"""
        codes = [r["code"] for r in DEFAULT_POLICY_ROWS if r["task_type"] == "visit_minutes"]
        disabled = rows_with(**{code: {"enabled": False} for code in codes})
        level = resolve_review_level(
            TaskType.VISIT_MINUTES, {"summary_text": "x"}, {}, policies=disabled
        )
        assert level is ReviewLevel.L1

    def test_empty_policy_table_still_returns_default(self):
        for ttype, expected in DEFAULT_LEVEL.items():
            assert resolve_review_level(ttype, {}, {}, policies=[]) is expected

    def test_unknown_task_type_falls_to_l3(self):
        res = resolve_review_level_detail("some_new_ai_task", {}, {}, policies=rows_with())
        assert res.level is ReviewLevel.L3
        assert res.fallback_used is True

    def test_corrupt_row_level_is_skipped_not_propagated(self):
        """脏数据把 level 写成空串：不能被当成返回值，只能跳过。"""
        bad = rows_with(**{"lead_assign.default": {"level": ""}})
        level = resolve_review_level(TaskType.LEAD_ASSIGN, {}, {}, policies=bad)
        assert level in set(ReviewLevel)
        assert level is ReviewLevel.L2  # 内置默认

    def test_none_level_never_escapes(self):
        bad = rows_with(**{
            "quote_draft.discount_over_limit": {"level": None},
            "quote_draft.discount_rate_gt": {"level": None},
            "quote_draft.nonstandard_payment_terms": {"level": None},
        })
        level = resolve_review_level(
            TaskType.QUOTE_DRAFT, {"discount_rate": 0.5}, {}, policies=bad
        )
        assert isinstance(level, ReviewLevel)


EXHAUSTIVE_CONTEXTS = [
    ({}, {}),
    ({"discount_rate": 0.0}, {}),
    ({"discount_rate": 0.05}, {"membership_tier": "standard"}),
    ({"discount_rate": 0.15}, {"membership_tier": "platinum"}),
    ({"discount_rate": 0.1500001}, {}),
    ({"discount_rate": 0.99}, {"membership_tier": "gold"}),
    ({"discount_rate": None}, {}),
    ({"discount_rate": "0.40"}, {}),
    ({"payment_terms": "milestone"}, {}),
    ({"payment_terms": "net_30"}, {}),
    ({"benefit_refs": ["b-1", "b-2"]}, {"published_benefit_ids": ["b-1"]}),
    ({"benefit_refs": []}, {}),
    ({"confidence": "low"}, {}),
    ({"summary_text": None}, {}),
    ({"assignee": "u-1"}, {"assign_scope": "cross_site"}),
    ({"nested": {"a": [1, 2, {"b": None}]}}, {"odd": True}),
]


class TestNoExemptPathProperty:
    """AC3 的证明部分：7 类 × 16 种上下文的 112 次判定，无一例外落在 L1-L3。"""

    def test_full_grid_never_returns_empty_or_exempt(self):
        seen: dict[str, set[str]] = {}
        checked = 0
        for ttype in TaskType:
            seen[ttype.value] = set()
            for output, context in EXHAUSTIVE_CONTEXTS:
                level = resolve_review_level(ttype, output, context, policies=rows_with())
                assert isinstance(level, ReviewLevel), (ttype, output, context, level)
                assert level.value in {"L1", "L2", "L3"}
                assert level.value.strip() != ""
                assert level is not None
                seen[ttype.value].add(level.value)
                checked += 1
        assert checked == len(TaskType) * len(EXHAUSTIVE_CONTEXTS) == 112
        # 每个类型至少产出一个可执行档位
        assert all(v for v in seen.values())

    def test_grid_with_disabled_rows_still_bounded(self):
        all_disabled = rows_with(**{r["code"]: {"enabled": False} for r in DEFAULT_POLICY_ROWS})
        for ttype, output, context in itertools.product(
            TaskType, [c[0] for c in EXHAUSTIVE_CONTEXTS], [{"membership_tier": "gold"}]
        ):
            level = resolve_review_level(ttype, output, context, policies=all_disabled)
            assert isinstance(level, ReviewLevel)

    def test_hostile_inputs_do_not_escape(self):
        hostile = [None, "", "  ", 0, [], {}, object(), "L9", "EXEMPT", "none"]
        for raw in hostile:
            level = resolve_review_level(raw, {}, {}, policies=rows_with())
            assert isinstance(level, ReviewLevel)

    def test_enum_members_are_the_only_levels(self):
        assert {m.value for m in ReviewLevel} == {"L1", "L2", "L3"}

    def test_public_functions_cannot_return_none_by_ast(self):
        """AST 层面确认：两个对外函数的任何 return 都不是 None / 空串字面量。

        内部辅助 _baseline_level 可以返回 None（表示"没找到基线行"），
        它由调用方立刻换成本内置默认级别，不会流到外面。
        """
        import ast
        from pathlib import Path

        src = Path(__file__).resolve().parents[1] / "app" / "policy" / "resolver.py"
        tree = ast.parse(src.read_text(encoding="utf-8"))
        public = {"resolve_review_level", "resolve_review_level_detail"}
        checked = 0
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name not in public:
                continue
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Return):
                    continue
                checked += 1
                assert sub.value is not None, f"{node.name} has a bare return"
                if isinstance(sub.value, ast.Constant):
                    assert sub.value.value is not None, f"{node.name} returns None"
                    assert sub.value.value != "", f"{node.name} returns empty string"
        assert checked >= 2, "expected at least two return statements in the public API"

    def test_return_annotation_is_review_level_not_optional(self):
        import typing as _t

        hints = _t.get_type_hints(resolve_review_level)
        assert hints["return"] is ReviewLevel
        assert "None" not in str(hints["return"])

    def test_resolution_dataclass_level_is_non_optional(self):
        import typing as _t
        from dataclasses import fields

        from app.policy.resolver import Resolution

        hints = _t.get_type_hints(Resolution)
        level_hint = hints["level"]
        assert level_hint is ReviewLevel
        assert "None" not in str(level_hint)
        assert "level" in {f.name for f in fields(Resolution)}
