"""种子数据：幂等、不覆盖人工修改、与代码常量一致。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import ReviewPolicy
from app.policy.defaults import DEFAULT_LEVEL, DEFAULT_POLICY_ROWS
from app.policy.enums import TaskType
from app.policy.seed import seed_default_policies


def count(session) -> int:
    return session.execute(select(func.count()).select_from(ReviewPolicy)).scalar_one()


class TestSeed:
    def test_first_run_inserts_all_rows(self, session):
        result = seed_default_policies(session)
        session.commit()
        assert result.inserted == len(DEFAULT_POLICY_ROWS)
        assert count(session) == len(DEFAULT_POLICY_ROWS)

    def test_second_run_inserts_nothing(self, session):
        seed_default_policies(session)
        session.commit()
        again = seed_default_policies(session)
        session.commit()
        assert again.inserted == 0
        assert count(session) == len(DEFAULT_POLICY_ROWS)

    def test_idempotent_over_ten_runs(self, session):
        for _ in range(10):
            seed_default_policies(session)
            session.commit()
        assert count(session) == len(DEFAULT_POLICY_ROWS)

    def test_seed_does_not_reenable_a_disabled_row(self, session):
        """管理员停用后重跑种子，不能被悄悄改回 true。"""
        seed_default_policies(session)
        session.commit()
        row = session.execute(
            select(ReviewPolicy).where(ReviewPolicy.code == "quote_draft.discount_over_limit")
        ).scalar_one()
        row.enabled = False
        row.note = "人工临时关闭"
        session.commit()

        seed_default_policies(session)
        session.commit()

        fresh = session.execute(
            select(ReviewPolicy).where(ReviewPolicy.code == "quote_draft.discount_over_limit")
        ).scalar_one()
        assert fresh.enabled is False
        assert fresh.note == "人工临时关闭"

    def test_seed_rows_match_code_constants(self, session):
        seed_default_policies(session)
        session.commit()
        rows = list(session.execute(select(ReviewPolicy)).scalars())
        by_type: dict[str, set[str]] = {}
        for row in rows:
            by_type.setdefault(row.task_type, set()).add(row.level)
        assert set(by_type) == {t.value for t in TaskType}
        for ttype, levels in by_type.items():
            baseline = session.execute(
                select(ReviewPolicy).where(
                    ReviewPolicy.task_type == ttype,
                    ReviewPolicy.condition_json.is_(None),
                )
            ).scalar_one()
            assert baseline.level == DEFAULT_LEVEL[TaskType(ttype)].value

    def test_every_task_type_has_baseline_row(self, seeded_session):
        for ttype in TaskType:
            rows = list(seeded_session.execute(
                select(ReviewPolicy).where(
                    ReviewPolicy.task_type == ttype.value,
                    ReviewPolicy.condition_json.is_(None),
                )
            ).scalars())
            assert len(rows) == 1, ttype

    def test_condition_rows_only_use_declared_operators(self, seeded_session):
        rows = list(seeded_session.execute(select(ReviewPolicy)).scalars())
        ops = set()
        for row in rows:
            cond = row.condition_json
            if not cond:
                continue
            ops.add(cond["op"])
        assert ops == {"eq", "gt", "in", "exists"}

    def test_l3_rows_exist_for_three_business_triggers(self, seeded_session):
        rows = list(seeded_session.execute(
            select(ReviewPolicy).where(ReviewPolicy.level == "L3")
        ).scalars())
        codes = {r.code for r in rows}
        assert "quote_draft.discount_over_limit" in codes
        assert "quote_draft.nonstandard_payment_terms" in codes
        assert "proposal_draft.unpublished_benefit" in codes

    def test_ids_are_stable_uuid5(self, tmp_path, session):
        from app.policy.defaults import policy_id

        seed_default_policies(session)
        session.commit()
        row = session.execute(
            select(ReviewPolicy).where(ReviewPolicy.code == "lead_enrich.default")
        ).scalar_one()
        assert str(row.id) == str(policy_id(row.org_id, "lead_enrich.default"))
