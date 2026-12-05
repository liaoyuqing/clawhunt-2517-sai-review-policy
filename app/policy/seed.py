"""默认策略种子：可重复执行、不重复插入、不改动已被人工修改的行。

幂等三件套
----------
1. 主键 uuid5(org_id:code) —— 同一行永远同一个 id
2. (org_id, code) 唯一约束 + ON CONFLICT DO NOTHING
3. 已存在的行**一律不动**：管理员把某条 enabled 改 false 之后重跑种子，
   不能把它悄悄改回 true —— 那会绕过审计、也让"停用"形同虚设。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models import ReviewPolicy
from app.policy.defaults import DEFAULT_POLICY_ROWS


@dataclass(frozen=True, slots=True)
class SeedResult:
    inserted: int
    existing: int
    total: int

    def as_dict(self) -> dict[str, int]:
        return {"inserted": self.inserted, "existing": self.existing, "total": self.total}


def _row_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "org_id": row["org_id"],
        "site_id": row["site_id"],
        "code": row["code"],
        "task_type": row["task_type"],
        "level": row["level"],
        "priority": row["priority"],
        "condition_json": row["condition_json"],
        "enabled": row["enabled"],
        "note": row["note"],
        "created_by": row["created_by"],
        "version": 1,
    }


def seed_default_policies(session: Session) -> SeedResult:
    """插入缺失的默认策略行，返回本次新增条数。可重复调用。"""
    payloads = [_row_payload(row) for row in DEFAULT_POLICY_ROWS]
    existing = {
        code
        for (code,) in session.execute(
            select(ReviewPolicy.code).where(
                ReviewPolicy.org_id == payloads[0]["org_id"] if payloads else False
            )
        )
    }
    inserted = 0
    dialect = session.get_bind().dialect.name
    for payload in payloads:
        if payload["code"] in existing:
            continue
        if dialect == "postgresql":
            stmt = (
                pg_insert(ReviewPolicy.__table__)
                .values(**payload)
                .on_conflict_do_nothing(index_elements=["org_id", "code"])
            )
            result = session.execute(stmt)
            inserted += 1 if (result.rowcount or 0) > 0 else 0
        else:
            # SQLite / 其它：先查后插；唯一约束兜底
            found = session.execute(
                select(ReviewPolicy.id).where(
                    ReviewPolicy.org_id == payload["org_id"],
                    ReviewPolicy.code == payload["code"],
                )
            ).first()
            if found:
                continue
            session.add(ReviewPolicy(**payload))
            inserted += 1
        existing.add(payload["code"])
    session.flush()
    total = session.execute(select(ReviewPolicy.id)).all()
    return SeedResult(inserted=inserted, existing=len(existing), total=len(total))
