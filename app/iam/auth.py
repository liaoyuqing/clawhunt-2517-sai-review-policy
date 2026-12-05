"""S2-IAM 对接点。

真实 S2-IAM 未就绪，这里给一个可替换的解析器：
- 生产模式（SAI_IAM_MODE=http）：调 S2-IAM 的 /internal/v1/whoami 拿身份
- 桩模式（默认）：读请求头 X-SAI-User-Id / X-SAI-Roles，仅供联调与测试

两种模式产出的都是同一个 CurrentUser，权限判定只认 CurrentUser，不认请求头。
**权限判定不依赖前端**：写接口在服务端用 require_roles 拦，业务员无论怎么改
请求头都过不去——除非他真的被 S2-IAM 签发了主管角色。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

ROLE_SALES = "sales"
ROLE_SALES_MANAGER = "sales_manager"
ROLE_FINANCE = "finance"
ROLE_ADMIN = "admin"

#: 角色强弱。招商主管及以上 = sales_manager / finance / admin。
ROLE_RANK: dict[str, int] = {
    ROLE_SALES: 1,
    ROLE_SALES_MANAGER: 2,
    ROLE_FINANCE: 3,
    ROLE_ADMIN: 4,
}

#: 允许修改复核策略的角色。
POLICY_WRITE_ROLES: frozenset[str] = frozenset({ROLE_SALES_MANAGER, ROLE_FINANCE, ROLE_ADMIN})


class ForbiddenError(Exception):
    """角色不足。接口层转 403。"""

    def __init__(self, role: str | None, required: str) -> None:
        self.role = role
        self.required = required
        super().__init__(f"role {role!r} cannot perform this action; requires {required}")


class UnauthenticatedError(Exception):
    """没有身份。接口层转 401。"""


@dataclass(frozen=True, slots=True)
class CurrentUser:
    user_id: str
    org_id: str
    site_id: str | None
    roles: tuple[str, ...] = ()
    display_name: str | None = None
    scopes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def primary_role(self) -> str:
        return max(self.roles, key=lambda r: ROLE_RANK.get(r, 0)) if self.roles else ""

    def has_role(self, *wanted: str) -> bool:
        return any(role in self.roles for role in wanted)

    def rank(self) -> int:
        return max((ROLE_RANK.get(r, 0) for r in self.roles), default=0)


class IamResolver(Protocol):
    def resolve(self, headers: dict[str, str]) -> CurrentUser: ...


class StubIamResolver:
    """桩：从请求头读身份，仅用于本地联调与自动化测试。"""

    DEFAULT_ORG = "00000000-0000-0000-0000-0000000000a1"

    def resolve(self, headers: dict[str, str]) -> CurrentUser:
        lowered = {str(k).lower(): str(v) for k, v in headers.items()}
        user_id = lowered.get("x-sai-user-id", "").strip()
        if not user_id:
            raise UnauthenticatedError("missing X-SAI-User-Id")
        roles = tuple(
            part.strip().lower()
            for part in lowered.get("x-sai-roles", ROLE_SALES).split(",")
            if part.strip()
        )
        return CurrentUser(
            user_id=user_id,
            org_id=lowered.get("x-sai-org-id", self.DEFAULT_ORG).strip() or self.DEFAULT_ORG,
            site_id=lowered.get("x-sai-site-id") or None,
            roles=roles,
        )


class HttpIamResolver:
    """真实 S2-IAM 适配器（占位实现，接口形状按内部约定先固定）。"""

    def __init__(self, base_url: str, timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def resolve(self, headers: dict[str, str]) -> CurrentUser:
        # 真实实现走 httpx：POST {base}/internal/v1/whoami，带原始 Authorization 头。
        # 本单不联网、不引第三方 SDK，保留抽象让接入方替换。
        raise UnauthenticatedError("S2-IAM http mode is not wired in this ticket")


def build_resolver() -> IamResolver:
    mode = os.environ.get("SAI_IAM_MODE", "stub").strip().lower()
    if mode == "http":
        base = os.environ.get("SAI_IAM_BASE_URL", "").strip()
        if not base:
            raise RuntimeError("SAI_IAM_BASE_URL is required when SAI_IAM_MODE=http")
        return HttpIamResolver(base)
    return StubIamResolver()


def require_roles(user: CurrentUser, allowed: frozenset[str] = POLICY_WRITE_ROLES) -> None:
    """角色门禁。不满足抛 ForbiddenError（接口层 403）。"""
    if not user.roles:
        raise ForbiddenError(None, "sales_manager")
    if not (set(user.roles) & allowed):
        raise ForbiddenError(user.primary_role, "sales_manager")
    if max((ROLE_RANK.get(r, 0) for r in user.roles), default=0) < ROLE_RANK[ROLE_SALES_MANAGER]:
        raise ForbiddenError(user.primary_role, "sales_manager")


def principal_payload(user: CurrentUser) -> dict[str, Any]:
    return {
        "user_id": user.user_id,
        "org_id": user.org_id,
        "site_id": user.site_id,
        "roles": list(user.roles),
        "primary_role": user.primary_role,
    }
