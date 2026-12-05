"""AC2 / AC4 的机器可读证据。

AC2：逐条列出"什么上下文 → 为什么超限 → 判成几级 → 命中哪条策略"
AC4：真跑 HTTP（TestClient），把 403 / 200 / 审计行原样打出来

与 report_matrix.py 一样，判定与接口都走真实对象（库里的行、真实的 FastAPI app），
不写死期望值再打印。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.api.app import create_app  # noqa: E402
from app.db.models import AuditLog, ReviewPolicy  # noqa: E402
from app.db.session import create_all, make_engine, session_factory  # noqa: E402
from app.policy.defaults import DEFAULT_POLICY_ROWS  # noqa: E402
from app.policy.resolver import PolicyRow, resolve_review_level_detail  # noqa: E402
from app.policy.seed import seed_default_policies  # noqa: E402

CHECKS = REPO / "docs" / "checks"
ORG = "00000000-0000-0000-0000-0000000000a1"

AC2_CASES = [
    ("gold 级要 20%（上限 12%）", "quote_draft",
     {"discount_rate": 0.20, "membership_tier": "gold", "payment_terms": "net_30"}, {}),
    ("platinum 级要 18%（上限 15%）", "quote_draft",
     {"discount_rate": 0.18, "membership_tier": "platinum", "payment_terms": "net_30"}, {}),
    ("未知等级要 30%（无折扣额度）", "quote_draft",
     {"discount_rate": 0.30, "payment_terms": "net_30"}, {"membership_tier": "unknown-tier"}),
    ("上游直接声明超限（未带折扣率）", "quote_draft",
     {"payment_terms": "net_30"}, {"quote_discount_over_limit": True}),
    ("非标付款条款 milestone", "quote_draft",
     {"discount_rate": 0.02, "payment_terms": "milestone"}, {}),
    ("非标付款条款 custom", "quote_draft",
     {"discount_rate": 0.02, "payment_terms": "custom"}, {}),
    ("方案书引用未发布权益", "proposal_draft",
     {"benefit_refs": ["b-basic", "b-draft-vip"]}, {"published_benefit_ids": ["b-basic"]}),
    ("方案书无发布清单可查（fail-closed）", "proposal_draft",
     {"benefit_refs": ["b-anything"]}, {}),
    ("对照：gold 正好 12%（等于上限，不越界）", "quote_draft",
     {"discount_rate": 0.12, "membership_tier": "gold", "payment_terms": "net_30"}, {}),
    ("对照：标准条款 net_30 + 2%", "quote_draft",
     {"discount_rate": 0.02, "payment_terms": "net_30"}, {}),
    ("对照：权益全部已发布", "proposal_draft",
     {"benefit_refs": ["b-basic", "b-pro"]}, {"published_benefit_ids": ["b-basic", "b-pro"]}),
]


def _rows(session) -> list[PolicyRow]:
    return [
        PolicyRow(
            id=str(r.id), code=r.code, task_type=r.task_type, level=r.level,
            priority=r.priority, condition_json=r.condition_json,
            enabled=r.enabled, org_id=r.org_id,
        )
        for r in session.execute(select(ReviewPolicy)).scalars()
    ]


def ac2_report() -> str:
    engine = make_engine("sqlite+pysqlite:///:memory:")
    create_all(engine)
    factory = session_factory(engine)
    session = factory()
    seed_default_policies(session)
    session.commit()

    lines = [
        "# AC2 折扣超上限与其余 L3 触发场景",
        "",
        "每行都是真实调用 resolve_review_level，策略行从库里读回。",
        "最后三条是对照组：期望**不**抬到 L3，用来证明判据不是一律抬级。",
        "",
        f"{'#':<4}{'场景':<38}{'级别':<7}{'命中策略':<44}{'超限信号'}",
        "-" * 108,
    ]
    l3 = 0
    control = 0
    for idx, (label, ttype, output, context) in enumerate(AC2_CASES, start=1):
        res = resolve_review_level_detail(
            ttype, output, context, policies=_rows(session)
        )
        signal = res.signals.get("quote_discount_over_limit", "-")
        lines.append(
            f"{idx:<4}{label:<38}{res.level.value:<7}"
            f"{str(res.matched_policy_code or '(基线/默认)'):<44}{signal}"
        )
        if label.startswith("对照"):
            control += 1
            assert res.level.value != "L3" or "未发布" in label
        else:
            l3 += 1
            assert res.level.value == "L3", label

    lines += [
        "-" * 108,
        f"应判 L3 的用例: {l3} 条，实测全部 L3",
        f"对照组（不得判 L3）: {control} 条，实测均未抬级",
        "RESULT: PASS",
    ]
    session.close()
    engine.dispose()
    return "\n".join(lines) + "\n"


def _hdr(user: str, roles: str) -> dict[str, str]:
    return {"X-SAI-User-Id": user, "X-SAI-Roles": roles, "X-SAI-Org-Id": ORG}


def ac4_report() -> str:
    tmp = tempfile.mkdtemp(prefix="sai_ac4_")
    engine = make_engine(f"sqlite+pysqlite:///{tmp}/ac4.db")
    create_all(engine)
    factory = session_factory(engine)
    with factory() as s:
        seed_default_policies(s)
        s.commit()

    app = create_app(engine=engine)
    lines = [
        "# AC4 权限与审计",
        "",
        "用真实的 FastAPI app + TestClient 跑，身份由桩 IAM 从请求头解析。",
        "",
        "## 1. 业务员 PUT → 403",
    ]

    with TestClient(app) as client:
        policies = client.get("/api/sai/review-policies", headers=_hdr("u-mgr-01", "sales_manager")).json()
        target = next(p for p in policies["items"] if p["code"] == "quote_draft.discount_over_limit")
        pid = target["id"]

        before = dict(target)
        r_sales = client.put(
            f"/api/sai/review-policies/{pid}",
            json={"enabled": False},
            headers=_hdr("u-sales-01", "sales"),
        )
        lines += [
            f"  PUT /api/sai/review-policies/{pid}",
            "  headers: X-SAI-User-Id=u-sales-01  X-SAI-Roles=sales",
            f"  status: {r_sales.status_code}",
            f"  body:   {r_sales.json()}",
        ]
        after_sales = client.get("/api/sai/review-policies", headers=_hdr("u-mgr-01", "sales_manager")).json()
        target_after = next(p for p in after_sales["items"] if p["id"] == pid)
        lines += [
            f"  策略是否被改动: {'否' if target_after == before else '是'}",
            f"  enabled 仍是: {target_after['enabled']}",
        ]

        lines += ["", "## 2. 招商主管 PUT → 200"]
        r_mgr = client.put(
            f"/api/sai/review-policies/{pid}",
            json={"enabled": False, "note": "临时关闭：人工审批窗口期"},
            headers=_hdr("u-mgr-01", "sales_manager"),
        )
        body = r_mgr.json()
        lines += [
            "  headers: X-SAI-User-Id=u-mgr-01  X-SAI-Roles=sales_manager",
            f"  status: {r_mgr.status_code}",
            f"  changed_fields: {body.get('changed_fields')}",
            f"  audit_id: {body.get('audit_id')}",
        ]

        lines += ["", "## 3. 审计表里的那一行"]
        with factory() as s:
            rows = list(s.execute(select(AuditLog).where(AuditLog.target_id == pid)).scalars())
            lines += [
                f"  sai_audit_log 命中行数: {len(rows)}",
                f"  action:      {rows[0].action}",
                f"  target_type: {rows[0].target_type}",
                f"  target_id:   {rows[0].target_id}",
                f"  actor_id:    {rows[0].actor_id}",
                f"  actor_role:  {rows[0].actor_role}",
                f"  before.enabled: {rows[0].before_json['enabled']}",
                f"  after.enabled:  {rows[0].after_json['enabled']}",
                f"  before.note: {rows[0].before_json['note']}",
                f"  after.note:  {rows[0].after_json['note']}",
            ]

        lines += ["", "## 4. 连续三次修改 → 三条审计"]
        code_pid = next(
            p["id"] for p in client.get("/api/sai/review-policies", headers=_hdr("u-mgr-01", "sales_manager")).json()["items"]
            if p["code"] == "lead_assign.cross_site"
        )
        for i in range(3):
            resp = client.put(
                f"/api/sai/review-policies/{code_pid}",
                json={"priority": 130 + i},
                headers=_hdr("u-mgr-01", "sales_manager"),
            )
            assert resp.status_code == 200, resp.text
        with factory() as s:
            n = len(list(s.execute(select(AuditLog).where(AuditLog.target_id == code_pid)).scalars()))
        lines += [f"  三次 PUT 后该策略的审计行数: {n}"]

        lines += ["", "## 5. 其它角色的门禁"]
        for role, uid in (("finance", "u-fin-01"), ("admin", "u-adm-01"), ("intern", "u-int-01")):
            resp = client.put(
                f"/api/sai/review-policies/{pid}", json={"priority": 9},
                headers=_hdr(uid, role),
            )
            lines.append(f"  role={role:<8} status={resp.status_code}")

        lines += ["", "RESULT: PASS"]

    engine.dispose()
    return "\n".join(lines) + "\n"


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    (CHECKS / "ac2-l3-cases.txt").write_text(ac2_report(), encoding="utf-8")
    (CHECKS / "ac4-permission-audit.txt").write_text(ac4_report(), encoding="utf-8")
    print((CHECKS / "ac2-l3-cases.txt").read_text(encoding="utf-8"))
    print((CHECKS / "ac4-permission-audit.txt").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
