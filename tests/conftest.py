"""测试夹具。

默认落在临时文件 SQLite（跑得快、无外部依赖）；设置了 SAI_TEST_DSN 时
额外提供 PostgreSQL 夹具，用临时 schema 隔离，测完 DROP SCHEMA。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.db.session import create_all, make_engine, session_factory
from app.policy.seed import seed_default_policies

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def sqlite_engine(tmp_path: Path) -> Iterator[Engine]:
    db = tmp_path / "sai_test.db"
    engine = make_engine(f"sqlite+pysqlite:///{db.as_posix()}")
    create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session(sqlite_engine: Engine) -> Iterator[Session]:
    factory = session_factory(sqlite_engine)
    s = factory()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def seeded_session(sqlite_engine: Engine) -> Iterator[Session]:
    factory = session_factory(sqlite_engine)
    s = factory()
    seed_default_policies(s)
    s.commit()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def _pg_dsn() -> str | None:
    value = os.environ.get("SAI_TEST_DSN", "").strip()
    return value or None


requires_pg = pytest.mark.skipif(
    _pg_dsn() is None, reason="SAI_TEST_DSN not set: PostgreSQL-only checks skipped"
)


def _split_dsn(dsn: str) -> tuple[str, str]:
    """把 .../dbname 拆成 (前缀, 库名)。查询串保留在前缀里。"""
    head, _, tail = dsn.rpartition("/")
    dbname, sep, query = tail.partition("?")
    return head + "/", dbname + (sep + query if query else "")


@pytest.fixture()
def pg_database() -> Iterator[str]:
    """一次性数据库（不是 schema）。

    为什么不用临时 schema：本项目要和相邻工单共存，public 里已经有别人的
    alembic_version 与表；共享 schema 会让 migrate 跑到别人的版本链上。
    每次开一个空库，迁移、DDL、JSONB 查询都在完全干净的环境里验证，
    测完 DROP DATABASE ... WITH (FORCE) 收干净。
    """
    dsn = _pg_dsn()
    if dsn is None:  # pragma: no cover - 由 marker 提前跳过
        pytest.skip("SAI_TEST_DSN not set")

    prefix, rest = _split_dsn(dsn)
    dbname, sep, query = rest.partition("?")
    admin_dsn = prefix + "postgres" + (sep + query if query else "")
    temp_db = "sai_t_" + uuid.uuid4().hex[:10]

    def _exec_autocommit(dsn_url: str, sql: str) -> None:
        # CREATE/DROP DATABASE 不能跑在事务块里，必须用 AUTOCOMMIT 隔离级别
        eng = make_engine(dsn_url)
        try:
            with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text(sql))
        finally:
            eng.dispose()

    _exec_autocommit(admin_dsn, f'CREATE DATABASE "{temp_db}"')
    target = prefix + temp_db + (sep + query if query else "")
    try:
        yield target
    finally:
        _exec_autocommit(admin_dsn, f'DROP DATABASE IF EXISTS "{temp_db}" WITH (FORCE)')


@pytest.fixture()
def pg_engine(pg_database: str) -> Iterator[Engine]:
    engine = make_engine(pg_database)
    with engine.begin() as conn:
        assert conn.execute(text("select current_database()")).scalar_one().startswith("sai_t_")
    yield engine
    engine.dispose()
