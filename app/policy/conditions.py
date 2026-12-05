"""condition_json 的四种算子：eq / gt / in / exists。

设计取舍
--------
条件是一段纯数据（存 JSONB），判定是纯函数，二者都不认识数据库也不认识 HTTP。
这样同一条策略既能被判定函数直接求值，也能被接口层原样回显、被审计日志记录。

字段寻址
--------
`field` 是点分路径，首段必须是 output / context / signals / task_type 之一：

    output.discount_rate          报价单草稿里的折扣率
    context.payment_terms         付款条款
    signals.quote_discount_over_limit   由价格规则表推导出的布尔信号

首段缺省时先查 output 再查 context，方便老数据平滑。

失败一律"不命中"
----------------
字段缺失、类型不匹配、算子不认识、value 形状不对 —— 全部返回 False（不命中），
绝不抛异常、绝不返回 True。因为"不命中"只会让策略继续往下匹配、最终回落到
该 task_type 的默认级别，是安全方向；反过来把异常当命中会把复核级别抬高到别人
没预期的档位，同样是错。安全性由判定函数的兜底保证，不靠条件求值兜底。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

OPERATORS: tuple[str, ...] = ("eq", "gt", "in", "exists")

ROOT_KEYS: tuple[str, ...] = ("output", "context", "signals", "task_type")

_MISSING = object()


class ConditionError(ValueError):
    """条件结构非法。只在校验/种子数据加载时使用，判定路径不会抛它。"""


@dataclass(frozen=True, slots=True)
class Condition:
    """一条原子条件：field 与 value 按 op 比较。"""

    op: str
    field: str
    value: Any = None

    def describe(self) -> str:
        if self.op == "exists":
            want = "存在" if self.value else "不存在"
            return f"{self.field} {want}"
        if self.op == "in":
            return f"{self.field} in {list(self.value)!r}"
        symbol = {"eq": "==", "gt": ">"}[self.op]
        return f"{self.field} {symbol} {self.value!r}"


def parse_condition(raw: Any) -> Condition:
    """把 condition_json 解析成 Condition；结构不对就抛 ConditionError。

    raw 允许三种形态：
      None / {}                       —— 无条件，恒不命中（这类策略等价于"永不触发"）
      {"op": ..., "field": ..., "value": ...}
      {"all": [ {...}, {...} ]}       —— 多条件与，任一不命中即不命中
    """
    if raw is None:
        return Condition(op="never", field="", value=None)
    if not isinstance(raw, Mapping):
        raise ConditionError(f"condition_json must be an object, got {type(raw).__name__}")
    if "all" in raw:
        parts = raw["all"]
        if not isinstance(parts, (list, tuple)) or not parts:
            raise ConditionError("condition_json.all must be a non-empty array")
        return Condition(op="all", field="", value=tuple(parse_condition(p) for p in parts))

    op = raw.get("op")
    if not isinstance(op, str) or op not in OPERATORS:
        raise ConditionError(f"unsupported op: {op!r}; allowed: {', '.join(OPERATORS)}")
    field = raw.get("field")
    if not isinstance(field, str) or not field.strip():
        raise ConditionError("condition_json.field must be a non-empty string")
    field = field.strip()

    if op == "exists":
        value = raw.get("value", True)
        if not isinstance(value, bool):
            raise ConditionError("exists requires a boolean value")
        return Condition(op="exists", field=field, value=value)

    if "value" not in raw:
        raise ConditionError(f"op {op} requires a value")
    value = raw["value"]

    if op == "in":
        if not isinstance(value, (list, tuple)) or not value:
            raise ConditionError("in requires a non-empty array value")
        return Condition(op="in", field=field, value=tuple(value))
    if op == "gt":
        if _to_number(value) is None:
            raise ConditionError("gt requires a numeric value")
        return Condition(op="gt", field=field, value=value)
    return Condition(op="eq", field=field, value=value)


def _to_number(value: Any) -> float | None:
    """把数字类入参收成 float；bool 不算数字（True == 1 的坑必须挡住）。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            out = float(value)
        except (TypeError, ValueError, InvalidOperation):
            return None
        return None if math.isnan(out) or math.isinf(out) else out
    return None


def _resolve_field(field: str, scope: Mapping[str, Any]) -> Any:
    parts = field.split(".")
    head, rest = parts[0], parts[1:]
    if head in ROOT_KEYS:
        node: Any = scope.get(head, _MISSING)
    else:
        # 首段不是根名：依次在 output / context / signals 里找，命中即定位
        node = _MISSING
        for layer in ("output", "context", "signals"):
            bucket = scope.get(layer)
            if isinstance(bucket, Mapping) and head in bucket:
                node = bucket[head]
                break
        if node is _MISSING:
            return _MISSING
    for part in rest:
        if node is _MISSING or node is None:
            return _MISSING
        if isinstance(node, Mapping):
            if part not in node:
                return _MISSING
            node = node[part]
        else:
            return _MISSING
    return node


def _values_equal(actual: Any, expected: Any) -> bool:
    """相等判定：布尔只与布尔比，数字按数值比，字符串大小写不敏感。"""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    a_num, e_num = _to_number(actual), _to_number(expected)
    if a_num is not None and e_num is not None:
        return math.isclose(a_num, e_num, rel_tol=0.0, abs_tol=1e-9)
    if isinstance(actual, str) and isinstance(expected, str):
        return actual.strip().lower() == expected.strip().lower()
    return actual == expected


def evaluate(cond: Condition, scope: Mapping[str, Any]) -> bool:
    """对一条条件求值。任何异常/缺失都收敛成 False。"""
    try:
        return _evaluate(cond, scope)
    except Exception:  # 防御：条件求值绝不影响判定流程
        return False


def _evaluate(cond: Condition, scope: Mapping[str, Any]) -> bool:
    if cond.op == "never":
        return False
    if cond.op == "all":
        return all(_evaluate(part, scope) for part in cond.value)

    actual = _resolve_field(cond.field, scope)
    if cond.op == "exists":
        present = actual is not _MISSING and actual is not None
        return present is bool(cond.value)

    if actual is _MISSING:
        return False
    if cond.op == "eq":
        return _values_equal(actual, cond.value)
    if cond.op == "in":
        return any(_values_equal(actual, candidate) for candidate in cond.value)
    if cond.op == "gt":
        left, right = _to_number(actual), _to_number(cond.value)
        if left is None or right is None:
            return False
        return left - right > 1e-9
    return False


def build_scope(
    *,
    output: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    signals: Mapping[str, Any] | None = None,
    task_type: str | None = None,
) -> dict[str, Any]:
    """组装求值域。三层互不覆盖：output 的键不会跑到 context 里。"""
    return {
        "output": dict(output or {}),
        "context": dict(context or {}),
        "signals": dict(signals or {}),
        "task_type": task_type,
    }
