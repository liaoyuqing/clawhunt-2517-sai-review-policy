"""引擎与会话工厂。连接串只从环境变量 SAI_DATABASE_URL 读取。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base


def database_url() -> str:
    """DSN 只来自环境变量；未配置时退到进程内 SQLite（仅本机/CI 用）。"""
    return os.environ.get("SAI_DATABASE_URL", "").strip() or "sqlite+pysqlite:///:memory:"


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def make_engine(url: str | None = None) -> Engine:
    target = url or database_url()
    kwargs: dict[str, object] = {"future": True, "pool_pre_ping": True}
    if is_sqlite(target):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(target, **kwargs)
    if is_sqlite(target):
        # SQLite 默认不校验外键，也默认不支持并发写；单连接内存库已经够用
        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _record):  # pragma: no cover - 驱动回调
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    return engine


def session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def create_all(engine: Engine) -> None:
    """建表。生产用 Alembic；本函数供测试与本地起库。"""
    Base.metadata.create_all(engine)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
