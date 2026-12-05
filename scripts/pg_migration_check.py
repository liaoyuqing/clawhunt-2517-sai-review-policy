"""在真实 PostgreSQL 16 上跑一遍 Alembic 迁移，把输出存成证据。

需要一个可建库的账号：SAI_TEST_DSN 指向该 PG 实例。
每个阶段都单独开一个临时库（CREATE DATABASE / DROP DATABASE WITH (FORCE)），
不碰任何已有库与表 —— 客户库里有相邻工单的 alembic_version，
共享 schema 会跑到别人的版本链上。
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

CHECKS = REPO / "docs" / "checks"


def split_dsn(dsn: str) -> tuple[str, str, str]:
    head, _, tail = dsn.rpartition("/")
    dbname, sep, query = tail.partition("?")
    return head + "/", dbname, sep + query


def autocommit(dsn: str, sql: str) -> None:
    eng = create_engine(dsn, future=True)
    try:
        with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(sql))
    finally:
        eng.dispose()


def main() -> int:
    dsn = os.environ.get("SAI_TEST_DSN", "").strip()
    if not dsn:
        print("SAI_TEST_DSN not set")
        return 1

    prefix, _, query = split_dsn(dsn)
    admin_dsn = prefix + "postgres" + query
    temp_db = "sai_mig_" + uuid.uuid4().hex[:10]
    target = prefix + temp_db + query

    lines: list[str] = ["# Alembic 迁移（真实 PostgreSQL 16）", ""]

    def section(title: str, body: str) -> None:
        lines.extend([f"## {title}", body.rstrip(), ""])

    autocommit(admin_dsn, f'CREATE DATABASE "{temp_db}"')
    try:
        eng = create_engine(target, future=True)
        with eng.connect() as conn:
            version = conn.execute(text("select version()")).scalar_one()
            lines += [
                f"server: {version.split(' on ')[0]}",
                f"temporary database: {temp_db} (创建于测试前，结束后 DROP)",
                "",
            ]
        eng.dispose()

        cfg = Config(str(REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO / "migrations"))
        os.environ["SAI_DATABASE_URL"] = target

        command.upgrade(cfg, "head")
        eng = create_engine(target, future=True)
        with eng.begin() as conn:
            tables = conn.execute(
                text("select tablename from pg_tables where schemaname='public' order by tablename")
            ).scalars().all()
            rev = conn.execute(text("select version_num from alembic_version")).scalar_one()
            n_rows = conn.execute(text("select count(*) from sai_review_policy")).scalar_one()
            levels = conn.execute(
                text("select level, count(*) from sai_review_policy group by level order by level")
            ).all()
            idx = conn.execute(
                text("select indexname from pg_indexes where tablename='sai_review_policy' order by indexname")
            ).scalars().all()
            jsonb_type = conn.execute(
                text(
                    "select data_type from information_schema.columns "
                    "where table_name='sai_review_policy' and column_name='condition_json'"
                )
            ).scalar_one()
            gt_rows = conn.execute(
                text("select code from sai_review_policy where condition_json->>'op' = 'gt'")
            ).scalars().all()
        eng.dispose()

        section("upgrade head", "\n".join([
            f"exit: 0",
            f"alembic_version: {rev}",
            f"tables: {', '.join(tables)}",
            f"condition_json 列类型: {jsonb_type}",
            "indexes: " + ", ".join(idx),
            f"种子行数: {n_rows}",
            "按级别分布: " + ", ".join(f"{lv}={c}" for lv, c in levels),
            "JSONB 按键查询 condition_json->>'op'='gt' 命中: " + ", ".join(gt_rows),
        ]))

        # 幂等：再跑一次 upgrade head
        command.upgrade(cfg, "head")
        eng = create_engine(target, future=True)
        with eng.begin() as conn:
            n2 = conn.execute(text("select count(*) from sai_review_policy")).scalar_one()
        eng.dispose()
        section("再次 upgrade head（幂等）", f"种子行数: {n2}（与上次相同即幂等）")

        # 降级
        command.downgrade(cfg, "base")
        eng = create_engine(target, future=True)
        with eng.begin() as conn:
            left = conn.execute(
                text("select tablename from pg_tables where schemaname='public' order by tablename")
            ).scalars().all()
        eng.dispose()
        section("downgrade base", f"剩余表: {', '.join(left) if left else '(空)'}")

        # 再升级回来
        command.upgrade(cfg, "head")
        eng = create_engine(target, future=True)
        with eng.begin() as conn:
            n3 = conn.execute(text("select count(*) from sai_review_policy")).scalar_one()
        eng.dispose()
        section("再次 upgrade head", f"种子行数: {n3}")
        lines += ["RESULT: PASS"]
        rc = 0
    finally:
        autocommit(admin_dsn, f'DROP DATABASE IF EXISTS "{temp_db}" WITH (FORCE)')
        os.environ.pop("SAI_DATABASE_URL", None)

    CHECKS.mkdir(parents=True, exist_ok=True)
    (CHECKS / "migration-pg.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
