"""接口测试：GET 列表、PUT 权限（AC4）、401/403/404/422 顺序、审计留痕。"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.app import create_app
from app.db.models import AuditLog, ReviewPolicy
from app.db.session import create_all, make_engine, session_factory
from app.policy.seed import seed_default_policies

ORG = "00000000-0000-0000-0000-0000000000a1"


@pytest.fixture()
def client(tmp_path) -> TestClient:
    db = tmp_path / "api.db"
    engine = make_engine(f"sqlite+pysqlite:///{db.as_posix()}")
    create_all(engine)
    factory = session_factory(engine)
    with factory() as s:
        seed_default_policies(s)
        s.commit()
    app = create_app(engine=engine)
    with TestClient(app) as c:
        yield c


def hdr(user="u-sales-01", roles="sales") -> dict[str, str]:
    return {"X-SAI-User-Id": user, "X-SAI-Roles": roles, "X-SAI-Org-Id": ORG}


def policy_id(client: TestClient, code: str) -> str:
    resp = client.get("/api/sai/review-policies", headers=hdr())
    assert resp.status_code == 200
    for item in resp.json()["items"]:
        if item["code"] == code:
            return item["id"]
    raise AssertionError(f"policy {code} not found")


class TestGetPolicies:
    def test_list_all(self, client):
        resp = client.get("/api/sai/review-policies", headers=hdr())
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] >= 7
        assert body["defaults"]["quote_draft"] == "L2"
        types = {item["task_type"] for item in body["items"]}
        assert types == {
            "lead_enrich", "lead_assess", "lead_dedup", "visit_minutes",
            "lead_assign", "quote_draft", "proposal_draft",
        }

    def test_filter_by_task_type(self, client):
        resp = client.get(
            "/api/sai/review-policies", params={"task_type": "quote_draft"}, headers=hdr()
        )
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert items and all(i["task_type"] == "quote_draft" for i in items)
        assert any(i["level"] == "L3" for i in items)

    def test_enabled_only(self, client):
        pid = policy_id(client, "lead_enrich.low_confidence")
        client.put(f"/api/sai/review-policies/{pid}", json={"enabled": False},
                   headers=hdr(roles="sales_manager"))
        resp = client.get("/api/sai/review-policies",
                          params={"enabled_only": True, "task_type": "lead_enrich"}, headers=hdr())
        assert all(i["enabled"] for i in resp.json()["items"])

    def test_requires_authentication(self, client):
        assert client.get("/api/sai/review-policies").status_code == 401

    def test_sales_can_read(self, client):
        assert client.get("/api/sai/review-policies", headers=hdr(roles="sales")).status_code == 200


class TestPutPermissionAc4:
    """AC4：业务员 PUT 403，主管 PUT 成功并产生审计记录。"""

    def test_sales_put_returns_403(self, client):
        pid = policy_id(client, "quote_draft.discount_over_limit")
        resp = client.put(
            f"/api/sai/review-policies/{pid}",
            json={"enabled": False},
            headers=hdr(user="u-sales-01", roles="sales"),
        )
        assert resp.status_code == 403
        detail = resp.json()["detail"]
        assert detail["code"] == "forbidden"
        assert detail["role"] == "sales"

    def test_sales_put_does_not_mutate_or_audit(self, client):
        pid = policy_id(client, "quote_draft.discount_over_limit")
        before = client.get("/api/sai/review-policies", headers=hdr()).json()
        target = next(i for i in before["items"] if i["id"] == pid)
        client.put(f"/api/sai/review-policies/{pid}", json={"enabled": False},
                   headers=hdr(roles="sales"))
        after = client.get("/api/sai/review-policies", headers=hdr()).json()
        target_after = next(i for i in after["items"] if i["id"] == pid)
        assert target_after == target, "403 请求不得改动任何字段"

    def test_manager_put_succeeds_and_writes_audit(self, client):
        pid = policy_id(client, "quote_draft.discount_over_limit")
        resp = client.put(
            f"/api/sai/review-policies/{pid}",
            json={"enabled": False, "note": "临时关闭，走人工审批"},
            headers=hdr(user="u-mgr-01", roles="sales_manager"),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["policy"]["enabled"] is False
        assert body["changed_fields"] == ["enabled", "note"]
        assert body["audit_id"]

        app = client.app
        factory = app.state.session_factory
        with factory() as s:
            rows = list(s.execute(
                select(AuditLog).where(AuditLog.target_id == pid)
            ).scalars())
        assert len(rows) == 1
        row = rows[0]
        assert row.action == "sai.review_policy.update"
        assert row.actor_id == "u-mgr-01"
        assert row.actor_role == "sales_manager"
        assert row.before_json["enabled"] is True
        assert row.after_json["enabled"] is False
        assert str(row.id) == body["audit_id"]

    def test_each_successful_put_appends_one_audit_row(self, client):
        pid = policy_id(client, "lead_assign.cross_site")
        for _ in range(3):
            r = client.put(f"/api/sai/review-policies/{pid}", json={"priority": 120},
                           headers=hdr(user="u-mgr-01", roles="sales_manager"))
            assert r.status_code == 200
        with client.app.state.session_factory() as s:
            rows = list(s.execute(select(AuditLog).where(AuditLog.target_id == pid)).scalars())
        assert len(rows) == 3

    def test_finance_and_admin_allowed(self, client):
        pid = policy_id(client, "lead_enrich.default")
        for role, user in (("finance", "u-fin-01"), ("admin", "u-adm-01")):
            r = client.put(f"/api/sai/review-policies/{pid}",
                           json={"priority": 5}, headers=hdr(user=user, roles=role))
            assert r.status_code == 200, role

    def test_unknown_role_is_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r = client.put(f"/api/sai/review-policies/{pid}", json={"priority": 5},
                       headers=hdr(user="u-x", roles="intern"))
        assert r.status_code == 403

    def test_forbidden_precedes_not_found(self, client):
        """业务员拿假 id：先吃 403，不该借 404 探测 id 是否存在。"""
        r = client.put(f"/api/sai/review-policies/{uuid.uuid4()}", json={"enabled": False},
                       headers=hdr(roles="sales"))
        assert r.status_code == 403

    def test_manager_on_missing_id_gets_404(self, client):
        r = client.put(f"/api/sai/review-policies/{uuid.uuid4()}", json={"enabled": False},
                       headers=hdr(roles="sales_manager"))
        assert r.status_code == 404


class TestPutValidation:
    def test_bad_level_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r = client.put(f"/api/sai/review-policies/{pid}", json={"level": "L9"},
                       headers=hdr(roles="sales_manager"))
        assert r.status_code == 422

    def test_exempt_level_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        for bad in ("", "none", "EXEMPT", "NONE"):
            r = client.put(f"/api/sai/review-policies/{pid}", json={"level": bad},
                           headers=hdr(roles="sales_manager"))
            assert r.status_code == 422, bad

    def test_bad_condition_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r = client.put(
            f"/api/sai/review-policies/{pid}",
            json={"condition_json": {"op": "regex", "field": "output.x", "value": "a"}},
            headers=hdr(roles="sales_manager"),
        )
        assert r.status_code == 422

    def test_unknown_field_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r = client.put(f"/api/sai/review-policies/{pid}",
                       json={"task_type": "lead_assign"}, headers=hdr(roles="sales_manager"))
        assert r.status_code == 422

    def test_empty_body_rejected(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r = client.put(f"/api/sai/review-policies/{pid}", json={},
                       headers=hdr(roles="sales_manager"))
        assert r.status_code == 422

    def test_version_increments_per_update(self, client):
        pid = policy_id(client, "lead_enrich.default")
        r1 = client.put(f"/api/sai/review-policies/{pid}", json={"priority": 7},
                        headers=hdr(roles="sales_manager"))
        assert r1.json()["policy"]["version"] == 2
        r2 = client.put(f"/api/sai/review-policies/{pid}", json={"priority": 8},
                        headers=hdr(roles="sales_manager"))
        assert r2.json()["policy"]["version"] == 3


class TestResolveEndpoint:
    def test_discount_over_limit_l3(self, client):
        r = client.post("/api/sai/review-level", headers=hdr(),
                        json={"task_type": "quote_draft",
                              "output": {"discount_rate": 0.30, "membership_tier": "gold",
                                         "payment_terms": "net_30"}})
        assert r.status_code == 200
        assert r.json()["level"] == "L3"
        assert r.json()["matched_policy_code"] == "quote_draft.discount_over_limit"

    def test_disable_single_row_then_falls_back(self, client):
        """AC3 走一遍真实 HTTP：PUT 停用后，POST 判定的结果回落默认级别。"""
        pid = policy_id(client, "quote_draft.nonstandard_payment_terms")
        r = client.put(f"/api/sai/review-policies/{pid}", json={"enabled": False},
                       headers=hdr(roles="sales_manager"))
        assert r.status_code == 200

        resp = client.post("/api/sai/review-level", headers=hdr(),
                           json={"task_type": "quote_draft",
                                 "output": {"discount_rate": 0.02, "payment_terms": "custom"},
                                 "context": {"membership_tier": "standard"}})
        body = resp.json()
        assert body["level"] == "L2"
        assert body["fallback_used"] is True

    def test_disable_one_l3_row_still_l3_via_other_row(self, client):
        """关掉信号行后，gt 行照样把它抬到 L3 —— 两道闸互不依赖。"""
        pid = policy_id(client, "quote_draft.discount_over_limit")
        client.put(f"/api/sai/review-policies/{pid}", json={"enabled": False},
                   headers=hdr(roles="sales_manager"))
        r = client.post("/api/sai/review-level", headers=hdr(),
                        json={"task_type": "quote_draft",
                              "output": {"discount_rate": 0.30, "membership_tier": "gold",
                                         "payment_terms": "net_30"}})
        assert r.json()["level"] == "L3"
        assert r.json()["matched_policy_code"] == "quote_draft.discount_rate_gt"

    def test_unknown_task_type_l3(self, client):
        r = client.post("/api/sai/review-level", headers=hdr(),
                        json={"task_type": "totally_new"})
        assert r.status_code == 200
        assert r.json()["level"] == "L3"

    def test_health(self, client):
        assert client.get("/healthz").json()["status"] == "ok"
