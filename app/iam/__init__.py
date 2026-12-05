"""S2-IAM 适配层：角色、数据范围与请求主体解析。"""

from app.iam.auth import (
    ROLE_RANK,
    CurrentUser,
    IamResolver,
    StubIamResolver,
    require_roles,
)

__all__ = ["ROLE_RANK", "CurrentUser", "IamResolver", "StubIamResolver", "require_roles"]
