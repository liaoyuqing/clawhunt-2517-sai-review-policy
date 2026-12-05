"""FastAPI 依赖：会话、身份、审计服务。

会话按请求开、按请求关；异常时回滚。身份解析与审计装配都在这里，
路由函数只拿现成的对象，不自己读环境变量。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.audit.service import AuditService, build_audit_service
from app.db.session import session_factory
from app.iam.auth import CurrentUser, UnauthenticatedError

REQUEST_ID_HEADER = "x-request-id"


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_current_user(request: Request) -> CurrentUser:
    resolver = request.app.state.iam_resolver
    headers = {k.lower(): v for k, v in request.headers.items()}
    user = resolver.resolve(headers)
    if not user.user_id:
        raise UnauthenticatedError("empty user id")
    return user


def get_audit(session: Session = Depends(get_session)) -> AuditService:
    return build_audit_service(session)


def get_request_id(request: Request) -> str:
    return request.headers.get(REQUEST_ID_HEADER) or str(uuid.uuid4())


__all__ = [
    "REQUEST_ID_HEADER",
    "get_audit",
    "get_current_user",
    "get_request_id",
    "get_session",
    "session_factory",
]
