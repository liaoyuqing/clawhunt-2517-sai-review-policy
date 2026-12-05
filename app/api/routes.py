"""两个（外加一个只读辅助）接口。

权限顺序刻意固定为：401 未认证 → 403 角色不足 → 404 不存在 → 422 参数非法。
先判角色再查资源，避免业务员通过 404/422 的差异探测策略 id 是否存在。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_audit, get_current_user, get_request_id, get_session
from app.api.schemas import (
    PolicyListOut,
    PolicyOut,
    PolicyUpdateIn,
    PolicyUpdateOut,
    ResolveIn,
    ResolveOut,
)
from app.audit.service import AuditService
from app.db.models import ReviewPolicy
from app.iam.auth import CurrentUser, ForbiddenError, require_roles
from app.policy.defaults import DEFAULT_LEVEL
from app.policy.resolver import PolicyRow, resolve_review_level_detail

router = APIRouter(prefix="/api/sai", tags=["sai-review-policy"])

AUDIT_READ_ROLES = ("sales_manager", "finance", "admin")


def _to_dict(row: ReviewPolicy) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "code": row.code,
        "org_id": row.org_id,
        "site_id": row.site_id,
        "task_type": row.task_type,
        "level": row.level,
        "condition_json": row.condition_json,
        "enabled": row.enabled,
        "priority": row.priority,
        "note": row.note,
        "version": row.version,
    }


def _org_filter(user: CurrentUser):
    return ReviewPolicy.org_id == user.org_id


@router.get("/review-policies", response_model=PolicyListOut)
def list_review_policies(
    task_type: str | None = Query(default=None, description="按任务类型过滤"),
    enabled_only: bool = Query(default=False, description="只看启用中的策略"),
    session: Session = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> PolicyListOut:
    """当前组织的策略清单。任何已认证角色都可读（业务员要知道自己被谁复核）。"""
    stmt = select(ReviewPolicy).where(
        _org_filter(user), ReviewPolicy.deleted_at.is_(None)
    )
    if task_type:
        stmt = stmt.where(ReviewPolicy.task_type == task_type)
    if enabled_only:
        stmt = stmt.where(ReviewPolicy.enabled.is_(True))
    stmt = stmt.order_by(
        ReviewPolicy.task_type.asc(), ReviewPolicy.priority.desc(), ReviewPolicy.code.asc()
    )
    rows = list(session.execute(stmt).scalars())
    return PolicyListOut(
        items=[PolicyOut(**_to_dict(row)) for row in rows],
        total=len(rows),
        defaults={t.value: lv.value for t, lv in DEFAULT_LEVEL.items()},
    )


@router.put("/review-policies/{policy_id}", response_model=PolicyUpdateOut)
def update_review_policy(
    policy_id: str,
    payload: PolicyUpdateIn,
    session: Session = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
    audit: AuditService = Depends(get_audit),
    request_id: str = Depends(get_request_id),
) -> PolicyUpdateOut:
    """修改一条策略。仅招商主管及以上；每次成功修改写一条审计。"""
    try:
        require_roles(user)
    except ForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "forbidden",
                "message": "仅招商主管及以上角色可修改复核策略",
                "role": exc.role,
                "required": exc.required,
            },
        ) from exc

    row = session.execute(
        select(ReviewPolicy).where(
            ReviewPolicy.id == policy_id,
            _org_filter(user),
            ReviewPolicy.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "策略不存在"},
        )

    changes = payload.changes()
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "empty_update", "message": "没有需要修改的字段"},
        )

    before = _to_dict(row)
    for key, value in changes.items():
        setattr(row, key, value)
    row.updated_by = user.user_id
    row.version = int(row.version or 1) + 1
    session.flush()

    after = _to_dict(row)
    audit_id = audit.record_policy_change(
        policy_id=str(row.id),
        actor_id=user.user_id,
        actor_role=user.primary_role,
        org_id=user.org_id,
        site_id=user.site_id,
        before=before,
        after=after,
        request_id=request_id,
    )
    return PolicyUpdateOut(
        policy=PolicyOut(**after),
        audit_id=audit_id,
        changed_fields=sorted(changes),
    )


@router.post("/review-level", response_model=ResolveOut)
def resolve_level(
    payload: ResolveIn,
    session: Session = Depends(get_session),
    user: CurrentUser = Depends(get_current_user),
) -> ResolveOut:
    """只读：拿当前库里的策略跑一次判定，供联调与前端预览。"""
    rows = list(
        session.execute(
            select(ReviewPolicy).where(
                _org_filter(user), ReviewPolicy.deleted_at.is_(None)
            )
        ).scalars()
    )
    resolution = resolve_review_level_detail(
        payload.task_type,
        payload.output,
        payload.context,
        policies=[PolicyRow(**_policy_row_kwargs(r)) for r in rows],
    )
    return ResolveOut(
        level=resolution.level.value,
        task_type=resolution.task_type,
        matched_policy_code=resolution.matched_policy_code,
        reason=resolution.reason,
        fallback_used=resolution.fallback_used,
        signals=resolution.signals,
    )


def _policy_row_kwargs(row: ReviewPolicy) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "code": row.code,
        "task_type": row.task_type,
        "level": row.level,
        "priority": row.priority,
        "condition_json": row.condition_json,
        "enabled": row.enabled,
        "org_id": row.org_id,
    }
