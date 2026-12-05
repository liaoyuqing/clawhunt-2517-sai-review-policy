"""condition_json 四种算子的单元测试。"""

from __future__ import annotations

import pytest

from app.policy.conditions import (
    ConditionError,
    build_scope,
    evaluate,
    parse_condition,
)


def ev(cond: dict, output=None, context=None, signals=None, task_type=None) -> bool:
    scope = build_scope(
        output=output, context=context, signals=signals, task_type=task_type
    )
    return evaluate(parse_condition(cond), scope)


class TestEq:
    def test_string_eq_is_case_and_space_insensitive(self):
        assert ev({"op": "eq", "field": "output.confidence", "value": "low"},
                  output={"confidence": " LOW "})

    def test_number_eq_tolerates_int_float(self):
        assert ev({"op": "eq", "field": "output.discount_rate", "value": 0.15},
                  output={"discount_rate": 0.1500000001})
        assert ev({"op": "eq", "field": "output.count", "value": 3}, output={"count": 3.0})

    def test_bool_is_not_number(self):
        # True == 1 的隐式转换必须挡住：布尔只与布尔相等
        assert not ev({"op": "eq", "field": "output.flag", "value": 1}, output={"flag": True})
        assert ev({"op": "eq", "field": "output.flag", "value": True}, output={"flag": True})

    def test_missing_field_is_not_a_match(self):
        assert not ev({"op": "eq", "field": "output.confidence", "value": "low"}, output={})


class TestGt:
    def test_gt_strict(self):
        cond = {"op": "gt", "field": "output.discount_rate", "value": 0.15}
        assert ev(cond, output={"discount_rate": 0.1501})
        assert not ev(cond, output={"discount_rate": 0.15})
        assert not ev(cond, output={"discount_rate": 0.1499})

    def test_gt_on_non_number_never_matches(self):
        cond = {"op": "gt", "field": "output.discount_rate", "value": 0.15}
        assert not ev(cond, output={"discount_rate": "0.30"})
        assert not ev(cond, output={"discount_rate": True})
        assert not ev(cond, output={})


class TestIn:
    def test_in_membership(self):
        cond = {"op": "in", "field": "output.payment_terms",
                "value": ["milestone", "net_60", "deposit_only", "custom"]}
        assert ev(cond, output={"payment_terms": "milestone"})
        assert ev(cond, output={"payment_terms": "NET_60"})
        assert not ev(cond, output={"payment_terms": "net_30"})

    def test_in_rejects_empty_list_at_parse_time(self):
        with pytest.raises(ConditionError):
            parse_condition({"op": "in", "field": "output.x", "value": []})


class TestExists:
    def test_exists_true(self):
        cond = {"op": "exists", "field": "output.summary_text", "value": True}
        assert ev(cond, output={"summary_text": "客户表示下季度扩充工位"})
        assert not ev(cond, output={})
        assert not ev(cond, output={"summary_text": None})

    def test_exists_false_fires_on_absence(self):
        cond = {"op": "exists", "field": "output.summary_text", "value": False}
        assert ev(cond, output={})
        assert ev(cond, output={"summary_text": None})
        assert not ev(cond, output={"summary_text": "有内容"})

    def test_exists_on_empty_string_still_counts_as_present(self):
        cond = {"op": "exists", "field": "output.summary_text", "value": True}
        assert ev(cond, output={"summary_text": ""})


class TestCompoundAndPath:
    def test_all_requires_every_part(self):
        cond = {"all": [
            {"op": "eq", "field": "task_type", "value": "quote_draft"},
            {"op": "gt", "field": "output.discount_rate", "value": 0.1},
        ]}
        assert ev(cond, output={"discount_rate": 0.2}, task_type="quote_draft")
        assert not ev(cond, output={"discount_rate": 0.2}, task_type="lead_enrich")
        assert not ev(cond, output={"discount_rate": 0.05}, task_type="quote_draft")

    def test_rootless_field_falls_back_through_layers(self):
        cond = {"op": "eq", "field": "assign_scope", "value": "group"}
        assert ev(cond, context={"assign_scope": "group"})
        assert ev(cond, output={"assign_scope": "group"})

    def test_signals_layer_is_separate_from_output(self):
        cond = {"op": "eq", "field": "signals.quote_discount_over_limit", "value": True}
        assert ev(cond, signals={"quote_discount_over_limit": True})
        # 同名键放在 output 里不算命中 signals
        assert not ev(cond, output={"quote_discount_over_limit": True})

    def test_deep_path(self):
        cond = {"op": "eq", "field": "output.meta.source", "value": "ai"}
        assert ev(cond, output={"meta": {"source": "ai"}})
        assert not ev(cond, output={"meta": {"source": "manual"}})
        assert not ev(cond, output={"meta": "not-a-mapping"})


class TestParseErrors:
    @pytest.mark.parametrize(
        "raw",
        [
            {"op": "regex", "field": "output.x", "value": "a"},
            {"op": "eq", "value": 1},
            {"op": "eq", "field": "", "value": 1},
            {"op": "gt", "field": "output.x", "value": "abc"},
            {"op": "exists", "field": "output.x", "value": "yes"},
            {"all": []},
            "not-an-object",
        ],
    )
    def test_invalid_conditions_raise_at_parse(self, raw):
        with pytest.raises(ConditionError):
            parse_condition(raw)

    def test_evaluate_never_raises_on_hostile_scope(self):
        cond = parse_condition({"op": "gt", "field": "output.x", "value": 1})
        assert evaluate(cond, {"output": None}) is False
        assert evaluate(cond, {}) is False
