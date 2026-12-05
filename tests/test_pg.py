"""PostgreSQL 16 专项：真实 PG 上的 DDL、JSONB、约束与 Alembic 迁移。

未设置 SAI_TEST_DSN 时整个文件跳过（默认 SQLite 已覆盖行为逻辑）。
设置方式见 README「PostgreSQL 检查」一节。
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import inspect, select, text

from tests.conftest import requires_pg

pytestmark = requires_pg


def test_jsonb_column_type(pg_engine):
    from app.db.session import create_all

    create_all(pg_engine)
    insp = inspect(pg_engine)
    assert "sai_review_policy" in insp.get_table_names()
    cols = {c["name"]: c for c in insp.get_columns("sai_review_policy")}
    assert set(cols) >= {
        "id", "org_id", "site_id", "code", "task_type", "level",
        "condition_json", "enabled", "priority", "note", "version",
        "created_at", "created_by", "updated_at", "updated_by", "deleted_at",
    }
    assert "JSONB" in str(cols["condition_json"]["type"]).upper()


def test_indexes_created(pg_engine):
    from app.db.session import create_all

    create_all(pg_engine)
    names = {i["name"] for i in inspect(pg_engine).get_indexes("sai_review_policy")}
    assert "ix_sai_review_policy_match" in names
    assert "ix_sai_review_policy_task_type" in names


def test_condition_json_roundtrip_and_query(pg_engine):
    from app.db.models import ReviewPolicy
    from app.db.session import create_all, session_factory
    from app.policy.seed import seed_default_policies

    create_all(pg_engine)
    factory = session_factory(pg_engine)
    with factory() as s:
        seed_default_policies(s)
        s.commit()
        row = s.execute(
            select(ReviewPolicy).where(ReviewPolicy.code == "quote_draft.discount_over_limit")
        ).scalar_one()
        assert row.condition_json == {
            "op": "eq", "field": "signals.quote_discount_over_limit", "value": True
        }

    # JSONB 按键查询：找出所有 gt 算子的策略
    with factory() as s:
        rows = s.execute(
            text(
                "SELECT code FROM sai_review_policy "
                "WHERE condition_json->>'op' = 'gt' ORDER BY code"
            )
        ).all()
    assert [r[0] for r in rows] == ["quote_draft.discount_rate_gt"]


def test_check_constraints_reject_bad_level(pg_engine):
    from app.db.session import create_all

    create_all(pg_engine)

    def attempt(sql: str) -> str:
        # 每条语句单独事务：PG 里失败后整个事务会进入 aborted 状态
        with pytest.raises(Exception) as exc:
            with pg_engine.begin() as conn:
                conn.execute(text(sql))
        return str(exc.value)

    bad_level = attempt(
        "INSERT INTO sai_review_policy (id, org_id, code, task_type, level, enabled, priority) "
        "VALUES (gen_random_uuid(), 'org-x', 'bad.level', 'lead_enrich', 'L9', true, 0)"
    )
    assert "ck_sai_review_policy_level" in bad_level

    bad_type = attempt(
        "INSERT INTO sai_review_policy (id, org_id, code, task_type, level, enabled, priority) "
        "VALUES (gen_random_uuid(), 'org-x', 'bad.type', 'unknown_task', 'L1', true, 0)"
    )
    assert "ck_sai_review_policy_task_type" in bad_type


def test_unique_org_code(pg_engine):
    from app.db.session import create_all

    create_all(pg_engine)
    stmt = (
        "INSERT INTO sai_review_policy (id, org_id, code, task_type, level, enabled, priority) "
        "VALUES (gen_random_uuid(), 'org-y', 'dup.code', 'lead_enrich', 'L1', true, 0)"
    )
    with pg_engine.begin() as conn:
        conn.execute(text(stmt))
    with pytest.raises(Exception) as exc:
        with pg_engine.begin() as conn:
            conn.execute(text(stmt))
    assert "uq_sai_review_policy_org_code" in str(exc.value)


def test_migration_upgrade_head(pg_engine):
    """真跑 alembic upgrade head：建表 + 种子一并落地。"""
    from alembic import command
    from alembic.config import Config

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(repo_root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(repo_root, "migrations"))

    saved = os.environ.get("SAI_DATABASE_URL")
    os.environ["SAI_DATABASE_URL"] = str(pg_engine.url)
    try:
        command.upgrade(cfg, "head")
    finally:
        if saved is None:
            os.environ.pop("SAI_DATABASE_URL", None)
        else:
            os.environ["SAI_DATABASE_URL"] = saved

    insp = inspect(pg_engine)
    assert "sai_review_policy" in insp.get_table_names()
    with pg_engine.begin() as conn:
        n = conn.execute(text("SELECT count(*) FROM sai_review_policy")).scalar_one()
    assert n >= 14

    # 再跑一次迁移到 head 应当是 no-op（幂等）
    os.environ["SAI_DATABASE_URL"] = str(pg_engine.url)
    try:
        command.upgrade(cfg, "head")
    finally:
        if saved is None:
            os.environ.pop("SAI_DATABASE_URL", None)
        else:
            os.environ["SAI_DATABASE_URL"] = saved
    with pg_engine.begin() as conn:
        n2 = conn.execute(text("SELECT count(*) FROM sai_review_policy")).scalar_one()
    assert n2 == n


def test_downgrade_then_upgrade(pg_engine):
    from alembic import command
    from alembic.config import Config

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(repo_root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(repo_root, "migrations"))

    saved = os.environ.get("SAI_DATABASE_URL")
    os.environ["SAI_DATABASE_URL"] = str(pg_engine.url)
    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        names = set(inspect(pg_engine).get_table_names())
        assert "sai_review_policy" not in names
        command.upgrade(cfg, "head")
        names = set(inspect(pg_engine).get_table_names())
        assert "sai_review_policy" in names
    finally:
        if saved is None:
            os.environ.pop("SAI_DATABASE_URL", None)
        else:
            os.environ["SAI_DATABASE_URL"] = saved
