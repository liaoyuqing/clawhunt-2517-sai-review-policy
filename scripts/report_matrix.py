"""生成机器可读的证据：默认级别矩阵、穷举判定网格、种子幂等计数。

产物（写入 docs/checks/）：
  ac1-matrix.txt    七类 task_type × 默认策略 → 判定结果
  ac3-grid.txt      7 类 × 16 种上下文 = 112 次判定，逐行记录级别
  seed-idempotent.txt  连续 10 次种子的行数变化

判定用的是**已落库的真实策略行**（先建库、种子、再从库里读回来），
不是内存常量 —— 这样证据覆盖了"读库 → 排序 → 求值"整条链路。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from sqlalchemy import func, select  # noqa: E402

from app.db.models import ReviewPolicy  # noqa: E402
from app.db.session import create_all, make_engine, session_factory  # noqa: E402
from app.policy.defaults import DEFAULT_LEVEL, DEFAULT_POLICY_ROWS  # noqa: E402
from app.policy.enums import ReviewLevel, TaskType  # noqa: E402
from app.policy.resolver import PolicyRow, resolve_review_level, resolve_review_level_detail  # noqa: E402
from app.policy.seed import seed_default_policies  # noqa: E402

CHECKS = REPO / "docs" / "checks"

SAMPLE_OUTPUT: dict[str, dict] = {
    "lead_enrich": {"confidence": "high", "company_name": "示例科技（虚构）"},
    "lead_assess": {"score": 78, "grade": "B"},
    "lead_dedup": {"candidate_count": 2},
    "visit_minutes": {"summary_text": "客户关注独立办公区与工位扩展"},
    "lead_assign": {"assignee": "u-sales-07"},
    "quote_draft": {"discount_rate": 0.05, "payment_terms": "net_30", "membership_tier": "standard"},
    "proposal_draft": {"benefit_refs": ["b-basic"]},
}

SAMPLE_CONTEXT: dict[str, dict] = {
    "lead_enrich": {},
    "lead_assess": {},
    "lead_dedup": {},
    "visit_minutes": {},
    "lead_assign": {"assign_scope": "single_site"},
    "quote_draft": {},
    "proposal_draft": {"published_benefit_ids": ["b-basic"]},
}

GRID_CONTEXTS = [
    ("空 output / 空 context", {}, {}),
    ("折扣 0", {"discount_rate": 0.0}, {}),
    ("折扣 5% standard", {"discount_rate": 0.05}, {"membership_tier": "standard"}),
    ("折扣 15% platinum（等于上限）", {"discount_rate": 0.15}, {"membership_tier": "platinum"}),
    ("折扣 15.00001%", {"discount_rate": 0.1500001}, {}),
    ("折扣 99% gold", {"discount_rate": 0.99}, {"membership_tier": "gold"}),
    ("折扣为 null", {"discount_rate": None}, {}),
    ("折扣是字符串 \"0.40\"", {"discount_rate": "0.40"}, {}),
    ("非标条款 milestone", {"payment_terms": "milestone"}, {}),
    ("标准条款 net_30", {"payment_terms": "net_30"}, {}),
    ("引用 2 项权益、只发布 1 项", {"benefit_refs": ["b-1", "b-2"]}, {"published_benefit_ids": ["b-1"]}),
    ("权益引用为空数组", {"benefit_refs": []}, {}),
    ("低置信度补全", {"confidence": "low"}, {}),
    ("纪要缺摘要", {"summary_text": None}, {}),
    ("跨园区分配", {"assignee": "u-1"}, {"assign_scope": "cross_site"}),
    ("嵌套异常结构", {"nested": {"a": [1, 2, {"b": None}]}}, {"odd": True}),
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


def build_session():
    engine = make_engine("sqlite+pysqlite:///:memory:")
    create_all(engine)
    factory = session_factory(engine)
    session = factory()
    seed_default_policies(session)
    session.commit()
    return engine, session


def ac1_matrix(session) -> str:
    rows = _rows(session)
    lines = [
        "# AC1 默认级别矩阵",
        "",
        "判定输入取自本表 SAMPLE 列，实际判定走的是库里的策略行（seed 后读回）。",
        "",
        f"{'task_type':<18}{'期望默认':<10}{'实测判定':<10}{'命中策略':<34}{'回落':<6}",
        "-" * 78,
    ]
    all_ok = True
    for ttype in TaskType:
        out = SAMPLE_OUTPUT[ttype.value]
        ctx = SAMPLE_CONTEXT[ttype.value]
        res = resolve_review_level_detail(
            ttype, out, ctx, policies=rows,
            published_benefit_ids={"b-basic"} if ttype is TaskType.PROPOSAL_DRAFT else None,
        )
        expected = DEFAULT_LEVEL[ttype]
        ok = res.level == expected
        all_ok = all_ok and ok
        lines.append(
            f"{ttype.value:<18}{expected.value:<10}{res.level.value:<10}"
            f"{str(res.matched_policy_code):<34}{'yes' if res.fallback_used else 'no':<6}"
        )
    lines += [
        "-" * 78,
        f"七类全部与默认策略一致: {'PASS' if all_ok else 'FAIL'}",
        f"task_type 覆盖数: {len(set(SAMPLE_OUTPUT))} / {len(TaskType)}",
        "",
        "说明：lead_enrich / visit_minutes / lead_assign 的示例输入特意避开条件行，",
        "      所以命中基线行、回落标记为 yes —— 这正是「无命中回落默认级别」的正常形态。",
    ]
    return "\n".join(lines) + "\n"


def ac3_grid(session) -> str:
    rows = _rows(session)
    lines = [
        "# AC3 穷举判定网格",
        "",
        f"维度：{len(TaskType)} 种 task_type × {len(GRID_CONTEXTS)} 种上下文 = "
        f"{len(TaskType) * len(GRID_CONTEXTS)} 次判定",
        "断言：每一次结果都是 L1/L2/L3 之一，不存在空值、None 或免复核。",
        "",
        f"{'task_type':<18}{'上下文':<34}{'判定':<8}{'命中策略'}",
        "-" * 96,
    ]
    bad = []
    counter = {"L1": 0, "L2": 0, "L3": 0}
    for ttype in TaskType:
        for label, out, ctx in GRID_CONTEXTS:
            level = resolve_review_level(ttype, out, ctx, policies=rows)
            if not isinstance(level, ReviewLevel) or level.value not in counter:
                bad.append((ttype.value, label, level))
                continue
            counter[level.value] += 1
            res = resolve_review_level_detail(ttype, out, ctx, policies=rows)
            lines.append(
                f"{ttype.value:<18}{label:<34}{level.value:<8}{res.matched_policy_code or '(基线/默认)'}"
            )
    total = len(TaskType) * len(GRID_CONTEXTS)
    lines += [
        "-" * 96,
        f"总判定次数: {total}",
        f"级别分布: L1={counter['L1']} L2={counter['L2']} L3={counter['L3']}",
        f"空值/越界结果: {len(bad)}",
        f"RESULT: {'PASS' if not bad and sum(counter.values()) == total else 'FAIL'}",
    ]
    return "\n".join(lines) + "\n"


def seed_idempotent() -> str:
    engine = make_engine("sqlite+pysqlite:///:memory:")
    create_all(engine)
    factory = session_factory(engine)
    session = factory()
    lines = [
        "# 种子幂等性",
        "",
        f"{'第 n 次':<8}{'插入':<8}{'已存在':<8}{'表内总行数'}",
        "-" * 36,
    ]
    first_total = 0
    for i in range(1, 11):
        result = seed_default_policies(session)
        session.commit()
        total = session.execute(select(func.count()).select_from(ReviewPolicy)).scalar_one()
        if i == 1:
            first_total = total
        lines.append(f"{i:<8}{result.inserted:<8}{result.existing:<8}{total}")
    lines += [
        "-" * 36,
        f"期望行数（DEFAULT_POLICY_ROWS）: {len(DEFAULT_POLICY_ROWS)}",
        f"第 1 次后行数: {first_total}；第 10 次后行数: {total}",
        f"重复插入: {'无' if first_total == total else '有（FAIL）'}",
        f"RESULT: {'PASS' if first_total == total == len(DEFAULT_POLICY_ROWS) else 'FAIL'}",
    ]
    session.close()
    return "\n".join(lines) + "\n"


def main() -> int:
    CHECKS.mkdir(parents=True, exist_ok=True)
    engine, session = build_session()
    try:
        (CHECKS / "ac1-matrix.txt").write_text(ac1_matrix(session), encoding="utf-8")
        (CHECKS / "ac3-grid.txt").write_text(ac3_grid(session), encoding="utf-8")
    finally:
        session.close()
        engine.dispose()
    (CHECKS / "seed-idempotent.txt").write_text(seed_idempotent(), encoding="utf-8")
    for name in ("ac1-matrix.txt", "ac3-grid.txt", "seed-idempotent.txt"):
        text = (CHECKS / name).read_text(encoding="utf-8")
        print(f"--- {name} ---")
        print(text.rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
