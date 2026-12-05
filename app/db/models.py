"""ORM 模型：sai_review_policy 与 sai_audit_log。

索引设计
--------
判定路径的查询形状固定为：where task_type = ? and enabled and deleted_at is null
order by priority desc —— 所以建 (task_type, enabled, priority) 复合索引。
(org_id, code) 唯一（仅对未软删的行生效），让种子可以 ON CONFLICT DO NOTHING 幂等。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.db.base import Base, OrgScoped, Timestamps, UUIDPrimaryKey

#: PG 用 JSONB（可建 GIN 索引、可按键查询），SQLite 退化为 JSON。
#: none_as_null=True 很关键：无条件的基线行要让 condition_json 真正是 SQL NULL，
#: 而不是 JSON 里的 'null' 字面量——否则 `condition_json IS NULL` 查不到基线行，
#: "停用条件行后回落默认级别" 就会失效。
JSONType = JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), "sqlite")


class ReviewPolicy(Base, UUIDPrimaryKey, OrgScoped, Timestamps):
    """sai_review_policy：一条"某类产出在某种条件下由谁复核"的规则。"""

    __tablename__ = "sai_review_policy"
    # 约束与 Alembic 迁移逐字对齐：这样 create_all（测试/本地）与 upgrade head
    # （生产）产出的表结构一致，不会出现"测试通过、上库才炸"的差异。
    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_sai_review_policy_org_code"),
        CheckConstraint(
            "level IN ('L1','L2','L3')", name="ck_sai_review_policy_level"
        ),
        CheckConstraint(
            "task_type IN ('lead_enrich','lead_assess','lead_dedup','visit_minutes',"
            "'lead_assign','quote_draft','proposal_draft')",
            name="ck_sai_review_policy_task_type",
        ),
        # 判定路径的查询形状：(task_type = ? AND enabled) ORDER BY priority DESC
        Index("ix_sai_review_policy_match", "task_type", "enabled", "priority"),
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(2), nullable=False)
    condition_json: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"), default=True
    )
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"), default=0
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"), default=1
    )

    def __repr__(self) -> str:  # pragma: no cover - 排障用
        return f"<ReviewPolicy {self.code} {self.task_type}->{self.level} p={self.priority}>"


class AuditLog(Base, UUIDPrimaryKey, OrgScoped, Timestamps):
    """sai_audit_log：策略变更审计。S2-AUDIT 未就绪时先落本表。"""

    __tablename__ = "sai_audit_log"

    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    before_json: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    after_json: Mapped[Any | None] = mapped_column(JSONType, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<AuditLog {self.action} {self.target_type}:{self.target_id}>"
