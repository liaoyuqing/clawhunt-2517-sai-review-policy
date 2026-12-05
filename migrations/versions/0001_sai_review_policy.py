"""建 sai_review_policy 与 sai_audit_log，并落默认策略种子。

Revision ID: 0001_sai_review_policy
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_sai_review_policy"
down_revision = None
branch_labels = None
depends_on = None

#: JSONB 在 PG 上启用；其它方言（CI 的 SQLite）退化为 JSON
JSON_TYPE = postgresql.JSONB(astext_type=sa.Text(), none_as_null=True).with_variant(
    sa.JSON(none_as_null=True), "sqlite"
)
UUID_TYPE = postgresql.UUID(as_uuid=False).with_variant(sa.String(36), "sqlite")


def upgrade() -> None:
    op.create_table(
        "sai_review_policy",
        sa.Column("id", UUID_TYPE, primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("task_type", sa.String(32), nullable=False),
        sa.Column("level", sa.String(2), nullable=False),
        sa.Column("condition_json", JSON_TYPE, nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "code", name="uq_sai_review_policy_org_code"),
        sa.CheckConstraint("level IN ('L1','L2','L3')", name="ck_sai_review_policy_level"),
        sa.CheckConstraint(
            "task_type IN ('lead_enrich','lead_assess','lead_dedup','visit_minutes',"
            "'lead_assign','quote_draft','proposal_draft')",
            name="ck_sai_review_policy_task_type",
        ),
    )
    op.create_index("ix_sai_review_policy_org_id", "sai_review_policy", ["org_id"])
    op.create_index("ix_sai_review_policy_task_type", "sai_review_policy", ["task_type"])
    # 判定路径的查询形状：(task_type, enabled, priority desc)
    op.create_index(
        "ix_sai_review_policy_match",
        "sai_review_policy",
        ["task_type", "enabled", "priority"],
    )

    op.create_table(
        "sai_audit_log",
        sa.Column("id", UUID_TYPE, primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(64), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=True),
        sa.Column("actor_id", sa.String(64), nullable=True),
        sa.Column("actor_role", sa.String(32), nullable=True),
        sa.Column("before_json", JSON_TYPE, nullable=True),
        sa.Column("after_json", JSON_TYPE, nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_sai_audit_log_org_id", "sai_audit_log", ["org_id"])
    op.create_index("ix_sai_audit_log_request_id", "sai_audit_log", ["request_id"])

    # 种子数据也在迁移里落一份：空库迁移完即可用，不依赖启动钩子。
    seed_default_policies()


def seed_default_policies() -> None:
    """写入默认策略。已存在同 (org_id, code) 的行一律跳过，重复执行安全。"""
    from app.policy.defaults import DEFAULT_POLICY_ROWS

    bind = op.get_bind()
    dialect = bind.dialect.name
    table = ReviewPolicyTable()

    for row in DEFAULT_POLICY_ROWS:
        payload = {
            "id": str(row["id"]),
            "org_id": row["org_id"],
            "site_id": row["site_id"],
            "code": row["code"],
            "task_type": row["task_type"],
            "level": row["level"],
            "condition_json": row["condition_json"],
            "enabled": row["enabled"],
            "priority": row["priority"],
            "note": row["note"],
            "created_by": row["created_by"],
            "version": 1,
        }
        exists = bind.execute(
            sa.select(sa.literal(1)).select_from(table).where(
                sa.and_(table.c.org_id == payload["org_id"], table.c.code == payload["code"])
            )
        ).first()
        if exists:
            continue
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            bind.execute(
                pg_insert(table)
                .values(**payload)
                .on_conflict_do_nothing(index_elements=["org_id", "code"])
            )
        else:
            bind.execute(sa.insert(table).values(**payload))


class ReviewPolicyTable:
    """轻量 table 构造，避免在迁移里 import ORM 模型（迁移必须与当前代码脱钩）。"""

    def __new__(cls) -> sa.TableClause:
        return sa.table(
            "sai_review_policy",
            sa.column("id", UUID_TYPE),
            sa.column("org_id", sa.String),
            sa.column("site_id", sa.String),
            sa.column("code", sa.String),
            sa.column("task_type", sa.String),
            sa.column("level", sa.String),
            sa.column("condition_json", JSON_TYPE),
            sa.column("enabled", sa.Boolean),
            sa.column("priority", sa.Integer),
            sa.column("note", sa.Text),
            sa.column("created_by", sa.String),
            sa.column("version", sa.Integer),
        )


def downgrade() -> None:
    op.drop_index("ix_sai_audit_log_request_id", table_name="sai_audit_log")
    op.drop_index("ix_sai_audit_log_org_id", table_name="sai_audit_log")
    op.drop_table("sai_audit_log")
    op.drop_index("ix_sai_review_policy_match", table_name="sai_review_policy")
    op.drop_index("ix_sai_review_policy_task_type", table_name="sai_review_policy")
    op.drop_index("ix_sai_review_policy_org_id", table_name="sai_review_policy")
    op.drop_table("sai_review_policy")
