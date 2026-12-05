"""逐条跑验收标准的检查脚本，把真实输出写进 docs/checks/。

用法：
    python scripts/run_checks.py            # 全部（无 PG 时相关用例自动 skip）
    python scripts/run_checks.py --pg       # 额外跑 PostgreSQL 16 专项

每条 AC 的日志固定四段：命令、退出码、pytest 汇总、关键断言输出。
不打印时间戳之类的易变内容，便于 diff 与人工核对。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECKS = REPO / "docs" / "checks"

AC_NODES = {
    "ac1": [
        "tests/test_resolver.py::TestAc1DefaultsPerTaskType",
        "tests/test_seed.py::TestSeed::test_seed_rows_match_code_constants",
        "tests/test_seed.py::TestSeed::test_every_task_type_has_baseline_row",
    ],
    "ac2": [
        "tests/test_resolver.py::TestAc2DiscountOverLimitGoesL3",
    ],
    "ac3": [
        "tests/test_resolver.py::TestAc3DisableFallsBackToDefault",
        "tests/test_resolver.py::TestNoExemptPathProperty",
    ],
    "ac4": [
        "tests/test_api.py::TestPutPermissionAc4",
        "tests/test_api.py::TestPutValidation",
    ],
}

EXTRA = {
    "conditions": ["tests/test_conditions.py"],
    "seed": ["tests/test_seed.py"],
    "api": ["tests/test_api.py"],
    "pg": ["tests/test_pg.py"],
}


def run_pytest(nodes: list[str], extra_args: list[str] | None = None) -> tuple[int, str]:
    # 注意：pytest.ini 里已有 -q，若再叠一个就成 -qq，末尾的 "N passed" 汇总行会被吃掉。
    # 这里用 -o addopts= 覆盖掉 ini 的 addopts，自己显式控制输出。
    cmd = [
        sys.executable, "-m", "pytest", *nodes,
        "-o", "addopts=", "-q", "-p", "no:cacheprovider", "--tb=short",
    ]
    if extra_args:
        cmd.extend(extra_args)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.run(
        cmd, cwd=str(REPO), capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def summarise(output: str) -> str:
    """取 pytest 的最后一行汇总（passed/failed 计数）。"""
    lines = [ln.strip() for ln in output.strip().splitlines() if ln.strip()]
    for line in reversed(lines):
        if " passed" in line or " failed" in line or " error" in line:
            return line
    for line in reversed(lines):
        if " skipped" in line:
            return line
    return lines[-1] if lines else "(no output)"


def write(name: str, body: str) -> None:
    CHECKS.mkdir(parents=True, exist_ok=True)
    (CHECKS / name).write_text(body, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg", action="store_true", help="include PostgreSQL 16 checks")
    args = parser.parse_args()

    CHECKS.mkdir(parents=True, exist_ok=True)
    overall = 0
    summary: dict[str, dict[str, object]] = {}

    for ac, nodes in AC_NODES.items():
        code, out = run_pytest(nodes)
        head = summarise(out)
        body = "\n".join([
            f"# {ac.upper()} check",
            "",
            "command: python -m pytest " + " ".join(nodes) + " -q",
            f"exit_code: {code}",
            f"summary: {head}",
            "",
            "--- pytest output ---",
            out.rstrip(),
            "",
        ])
        write(f"{ac}.log", body)
        summary[ac] = {"exit_code": code, "summary": head}
        if code != 0:
            overall = 1

    for name, nodes in EXTRA.items():
        if name == "pg" and not args.pg:
            continue
        code, out = run_pytest(nodes)
        head = summarise(out)
        body = "\n".join([
            f"# suite: {name}",
            "",
            "command: python -m pytest " + " ".join(nodes) + " -q",
            f"exit_code: {code}",
            f"summary: {head}",
            "",
            "--- pytest output ---",
            out.rstrip(),
            "",
        ])
        write(f"suite-{name}.log", body)
        summary[f"suite-{name}"] = {"exit_code": code, "summary": head}
        if code != 0:
            overall = 1

    # 全量汇总（供正文与 README 引用）
    code, out = run_pytest(["tests"])
    head = summarise(out)
    write("all-tests.log", "\n".join([
        "# Full test suite",
        "",
        "command: python -m pytest tests -q",
        f"exit_code: {code}",
        f"summary: {head}",
        "",
        "--- pytest output ---",
        out.rstrip(),
        "",
    ]))
    summary["all"] = {"exit_code": code, "summary": head}
    if code != 0:
        overall = 1

    write("summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print("checks written to docs/checks/")
    for key, value in summary.items():
        print(f"  {key:<14} exit={value['exit_code']}  {value['summary']}")
    print("RESULT:", "PASS" if overall == 0 else "FAIL")
    return overall


if __name__ == "__main__":
    raise SystemExit(main())
