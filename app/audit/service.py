"""审计服务：策略变更必须留痕。

S2-AUDIT 未就绪时先落本地 sai_audit_log（同一事务内写，变更与留痕同生共死）；
就绪后把 DbAuditSink 换成 HttpAuditSink 即可，调用方不动。
写失败必须让整个请求失败——审计缺口比拒绝一次改配置严重得多。
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.db.models import AuditLog


@dataclass(frozen=True, slots=True)
class AuditEvent:
    action: str
    target_type: str
    target_id: str | None
    actor_id: str | None
    actor_role: str | None
    org_id: str
    site_id: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    request_id: str | None = None


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> str: ...


class DbAuditSink:
    """落本地 sai_audit_log。返回审计行 id。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def record(self, event: AuditEvent) -> str:
        row = AuditLog(
            org_id=event.org_id,
            site_id=event.site_id,
            action=event.action,
            target_type=event.target_type,
            target_id=event.target_id,
            actor_id=event.actor_id,
            actor_role=event.actor_role,
            before_json=event.before,
            after_json=event.after,
            request_id=event.request_id,
            created_by=event.actor_id,
        )
        self.session.add(row)
        self.session.flush()  # 同一事务内可见；失败即抛，上层回滚
        return str(row.id)


class HttpAuditSink:
    """真实 S2-AUDIT 适配器（对接点，本单不联网）。"""

    def __init__(self, base_url: str, timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def record(self, event: AuditEvent) -> str:
        raise RuntimeError("S2-AUDIT http mode is not wired in this ticket")


class AuditService:
    def __init__(self, sink: AuditSink) -> None:
        self.sink = sink

    def record_policy_change(
        self,
        *,
        policy_id: str,
        actor_id: str,
        actor_role: str,
        org_id: str,
        site_id: str | None,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        request_id: str | None = None,
    ) -> str:
        return self.sink.record(
            AuditEvent(
                action="sai.review_policy.update",
                target_type="sai_review_policy",
                target_id=policy_id,
                actor_id=actor_id,
                actor_role=actor_role,
                org_id=org_id,
                site_id=site_id,
                before=before,
                after=after,
                request_id=request_id or str(uuid.uuid4()),
            )
        )


def build_audit_service(session: Session) -> AuditService:
    mode = os.environ.get("SAI_AUDIT_MODE", "db").strip().lower()
    if mode == "http":
        base = os.environ.get("SAI_AUDIT_BASE_URL", "").strip()
        if not base:
            raise RuntimeError("SAI_AUDIT_BASE_URL is required when SAI_AUDIT_MODE=http")
        return AuditService(HttpAuditSink(base))
    return AuditService(DbAuditSink(session))
