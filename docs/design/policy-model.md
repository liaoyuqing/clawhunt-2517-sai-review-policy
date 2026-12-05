# 复核级别策略：表结构、条件语言与判定顺序

## 1. 为什么是"策略表 + 判定函数"而不是散在代码里的 if

招商 AI 有七类产出，谁复核由业务规则决定，而业务规则会变（新会员等级、新付款方式、
某类输出临时收紧）。如果写成 if 链，每次调整都要发版；写成策略表，运营可以在
界面上改 enabled 与 priority，判定函数照旧，审计日志留痕。

代价是判定链变长、失败模式变多，所以下面两件事必须写死：

1. **条件语言只有四个算子**（eq / gt / in / exists），不做表达式求值
2. **判定函数在任何输入下都返回 L1/L2/L3 之一**，没有"免复核"这个出口

## 2. 表结构

`sai_review_policy`（统一业务列 org_id / site_id / created_at / created_by /
updated_at / updated_by / deleted_at 全部具备）：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| id | uuid | uuid5(org_id:code) 派生，种子可重复执行 |
| code | varchar(64) | 人类可读标识，如 `quote_draft.discount_over_limit` |
| task_type | varchar(32) | 七类之一，CHECK 约束封闭 |
| level | varchar(2) | L1 / L2 / L3，CHECK 约束封闭 |
| condition_json | jsonb | 四种算子；NULL 表示"无条件基线行" |
| enabled | boolean | 停用即跳过，不影响其它行 |
| priority | integer | 高者先匹配 |
| note | text | 给运营看的一句话解释 |
| version | integer | 每次 PUT +1，便于排障 |

约束与索引：

- `uq_sai_review_policy_org_code`：同 org 下 code 唯一 —— 种子幂等的落点
- `ck_sai_review_policy_level`：`level IN ('L1','L2','L3')` —— 数据库层面就没有"免复核"这个值
- `ck_sai_review_policy_task_type`：七类封闭枚举
- `ix_sai_review_policy_match (task_type, enabled, priority)`：判定查询的固定形状

`condition_json` 用 JSONB 而非 text：可以按 `condition_json->>'op'` 直接查
"哪些策略用了 gt 算子"（`tests/test_pg.py` 里就是这么断言的）。

**none_as_null=True 这个细节值一提**：不加它，SQLAlchemy 会把 Python 的 None
写成 JSON 字面量 `null`，于是 `condition_json IS NULL` 查不到基线行，
"停用条件行后回落默认级别"会静默失效。测试 `test_every_task_type_has_baseline_row`
就是这道防线的守卫。

## 3. 条件语言

```jsonc
{"op": "eq",     "field": "signals.quote_discount_over_limit", "value": true}
{"op": "gt",     "field": "output.discount_rate",              "value": 0.15}
{"op": "in",     "field": "output.payment_terms",              "value": ["milestone", "net_60"]}
{"op": "exists", "field": "output.summary_text",               "value": false}
{"all": [ {"op": "eq", "field": "task_type", "value": "quote_draft"}, ... ]}
```

`field` 首段是命名空间：`output` / `context` / `signals` / `task_type`。
三者不互相穿透 —— `output` 里的同名键不会让 `signals.x` 命中（单测有专门用例）。
首段缺省时按 output → context → signals 顺序查找，兼容早期数据。

四种算子的语义边界都做了限制，避免"看起来能匹配其实不能"：

| 算子 | 语义 | 明确不做的事 |
| --- | --- | --- |
| eq | 布尔只等布尔；数字按数值（1e-9 容差）；字符串忽略大小写与首尾空白 | 不做 True==1 的隐式转换 |
| gt | 严格大于，差值需超 1e-9 | 非数字（字符串 "0.30"、布尔）一律不命中 |
| in | 枚举成员，逐项按 eq 语义比较 | 空数组在解析期就报错 |
| exists | 字段存在且非 None | 空字符串算"存在" |

**求值失败的方向永远是"不命中"**，不抛异常。理由：不命中只会让匹配继续往下走、
最终回落默认级别；反过来把异常当命中会把复核级别抬到没预期的档位，同样是错。
安全性由判定函数的兜底保证，不靠条件求值兜底。

## 4. 判定顺序

```
resolve_review_level(task_type, output, context)
  ├─ 1. derive_signals()   价格规则上限、权益发布状态 → 布尔信号
  ├─ 2. 取该 task_type 的行，按 (-priority, -level_rank, code) 排序
  ├─ 3. 逐行：enabled? → 解析 condition_json → 求值 → 命中即返回该行 level
  └─ 4. 全部未命中：
         a. 该类型的基线行（enabled 且 condition_json IS NULL）→ 返回
         b. 否则代码内 DEFAULT_LEVEL → 返回
         c. task_type 认不出 → L3
```

排序里带上 `-level_rank` 与 `code` 是为了**确定性**：两条同优先级的策略同时命中时，
结果不能取决于数据库返回顺序。取更重的一档：多一道复核可以接受，少一道不行。

## 5. 信号层为什么单独存在

"折扣率超上限"不是 output 里的字段，而是 `discount_rate` 与价格规则表上限比较的结果。
让 condition_json 表达两个字段相减，条件语言就得变成小型表达式引擎 —— 既难审计
也没法给运营解释。所以比较在 `signals.py` 里做，条件只做 eq。

价格规则表属于相邻工单，本单给 `StubPriceRuleProvider`（standard 5% / silver 8% /
gold 12% / platinum 15%，全部虚构）。真实接入换实现即可，`PriceRuleProvider`
这个 Protocol 不变。

权益发布状态同理：查不到发布清单时，**任何引用都按"可能未发布"处理**（fail-closed），
宁可多一道 L3 也不漏审。

## 6. 三条 L3 触发链

| 业务条件 | 策略 code | 算子 | 为什么这样写 |
| --- | --- | --- | --- |
| 折扣率超价格规则上限 | quote_draft.discount_over_limit | eq on signal | 上限随会员等级变，比较放信号层 |
| 折扣率超全局硬上限 15% | quote_draft.discount_rate_gt | gt on output | 不依赖信号层，上游没传等级也能拦 |
| 非标付款条款 | quote_draft.nonstandard_payment_terms | in on output | 枚举封闭，新增条款要改策略 |
| 方案书引用未发布权益 | proposal_draft.unpublished_benefit | eq on signal | 同上，比较放信号层 |

前两条是**双重保险**：即使信号层判错（比如上游直接把 `quote_discount_over_limit`
声明成 false），gt 行仍能独立把级别抬到 L3。测试 `test_gt_operator_fires_without_tier_signal`
与 `test_disabling_one_of_two_independent_rules_keeps_the_other` 守住这个性质。
