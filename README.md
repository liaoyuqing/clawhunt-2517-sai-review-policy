# clawhunt-2517 · 招商 AI 复核级别策略表与判定函数

会员空间平台 Stage v（AI 辅助工具）· 模块：招商 AI · 工单 S5-SAI-003。

招商 AI 的每一份产出都要进复核队列，本仓库回答**由谁复核**：一张策略表
`sai_review_policy`、一个判定函数 `resolve_review_level(task_type, output, context)`、
两个 HTTP 接口、一份可重复执行的默认策略种子。

- 判定结果只有 `L1`（业务员本人）、`L2`（招商主管）、`L3`（主管 + 财务双人）三档
- 没有第四种可能：函数签名、枚举、数据库 CHECK 约束三处都把"免复核"堵死了

## 依赖

| 运行必需 | 版本 | 说明 |
| --- | --- | --- |
| Python | 3.11+ | 开发与实测用 3.11.9 |
| FastAPI | 0.115.6 | HTTP 层 |
| SQLAlchemy | 2.0.36 | ORM 2.0 声明式 |
| Alembic | 1.14.0 | 迁移 |
| psycopg | 3.2.3 | PostgreSQL 驱动 |
| pydantic | 2.10.4 | 请求校验 |

开发/测试另需 pytest 8.4.2 与 httpx 0.27.2（TestClient 依赖）。
**不联网、无第三方 SaaS SDK、无 Redis**；配置与密钥只从环境变量读取。

生产库为 PostgreSQL 16；单测在 SQLite 上跑（快、无外部依赖），
PG 专项测试用 `SAI_TEST_DSN` 指向真实 PG16 时才执行。

## 安装与运行

```bash
python -m pip install -r requirements.txt
cp .env.example .env          # 或直接导出环境变量
alembic upgrade head          # 建表 + 落默认策略（需 SAI_DATABASE_URL）
uvicorn app.api.app:app_factory --factory --host 0.0.0.0 --port 8000
```

未配置 `SAI_DATABASE_URL` 时，应用退到进程内 SQLite（仅供本机联调；
数据不持久，重启即空）。

环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| SAI_DATABASE_URL | 进程内 SQLite | PG 示例：`postgresql+psycopg://user:pass@host:5432/db` |
| SAI_IAM_MODE | stub | `stub` 读请求头；`http` 走 S2-IAM |
| SAI_IAM_BASE_URL | 空 | `http` 模式必填 |
| SAI_AUDIT_MODE | db | `db` 落本地审计表；`http` 走 S2-AUDIT |
| SAI_AUDIT_BASE_URL | 空 | `http` 模式必填 |
| SAI_SEED_ON_START | 1 | 启动时补种子（幂等） |

## 测试

```bash
# 1) 只跑无外部依赖的部分（SQLite）
python -m pytest tests -q

# 2) 加上 PostgreSQL 16 专项（每个用例开一个临时库，测完 DROP DATABASE）
export SAI_TEST_DSN='postgresql+psycopg://user:pass@host:5432/postgres'
python -m pytest tests/test_pg.py -q

# 3) 逐条 AC 取证，日志写到 docs/checks/
python scripts/run_checks.py            # 不跑 PG
python scripts/run_checks.py --pg       # 含 PG
```

`run_checks.py` 每条 AC 一个日志文件，固定四段：命令 / 退出码 / pytest 汇总 /
完整输出。末尾打印 `RESULT: PASS|FAIL`。

## 目录结构

```
app/
  policy/
    enums.py        TaskType（七类）与 ReviewLevel（三档），没有任何"免复核"成员
    conditions.py   四种算子：eq / gt / in / exists，纯函数、失败即不命中
    signals.py      从 output/context 推导信号（折扣上限、权益发布状态）
    defaults.py     默认级别映射 + 种子行（唯一来源，代码与数据共用）
    resolver.py     resolve_review_level / resolve_review_level_detail
    seed.py         幂等种子：uuid5 主键 + 唯一约束 + 不改动人工修改
  db/
    base.py         统一业务列（org_id/site_id/created_at/created_by/updated_at/deleted_at）
    models.py       ReviewPolicy、AuditLog
    session.py      引擎与会话（DSN 只来自环境变量）
  api/
    app.py          create_app / app_factory
    routes.py       GET /api/sai/review-policies、PUT /api/sai/review-policies/{id}
    schemas.py      Pydantic 出入参（level 只接受 L1/L2/L3）
    deps.py         会话、身份、审计依赖
  iam/auth.py       S2-IAM 适配点：CurrentUser + require_roles
  audit/service.py  S2-AUDIT 适配点：DbAuditSink / HttpAuditSink
migrations/         Alembic（0001 建表 + 种子）
tests/              7 个测试文件
scripts/run_checks.py  逐条 AC 取证
docs/design/policy-model.md  表结构、条件语言、判定顺序的说明
docs/checks/        实测日志（正文引用的证据都在这里）
```

## 接口

```
GET  /api/sai/review-policies?task_type=&enabled_only=   任意已认证角色可读
PUT  /api/sai/review-policies/{id}                       仅招商主管及以上
POST /api/sai/review-level                               只读判定预览
GET  /healthz
```

PUT 可改字段：`level`、`condition_json`、`enabled`、`priority`、`note`。
`task_type` 与 `code` 不在可改集合内 —— 改它们等于换一条规则，应该新建行。
每次成功修改写一条 `sai_audit_log`，before/after 全量快照。

权限顺序固定为 401 → 403 → 404 → 422：先判角色再查资源，业务员无法借 404/422
的差异探测策略 id 是否存在。

## 与相邻工单的对接点（mock 先行）

| 工单 | 本仓库的对接位置 | 现状 | 接入方式 |
| --- | --- | --- | --- |
| S2-IAM 身份与角色 | `app/iam/auth.py` `IamResolver` | `StubIamResolver` 读 `X-SAI-User-Id` / `X-SAI-Roles` 头 | 设置 `SAI_IAM_MODE=http` + `SAI_IAM_BASE_URL`，实现 `HttpIamResolver.resolve` |
| S2-AUDIT 审计日志 | `app/audit/service.py` `AuditSink` | `DbAuditSink` 落本地 `sai_audit_log`（同事务） | 设置 `SAI_AUDIT_MODE=http`，实现 `HttpAuditSink.record` |
| S5-GW 模型网关与复核队列 | 本单只产出级别，不消费队列 | 判定函数是纯函数，可被网关直接调用 | 网关在写完 AI 产出后调 `resolve_review_level`，按返回值路由到 L1/L2/L3 队列 |
| 价格/报价规则表 | `app/policy/signals.py` `PriceRuleProvider` | `StubPriceRuleProvider`（standard 5% / silver 8% / gold 12% / platinum 15%） | 实现同签名的查表 provider 注入即可 |
| 会员权益发布状态 | `derive_signals(published_benefit_ids=...)` | 无清单时 fail-closed（按未发布处理） | 传入已发布权益 id 集合 |

## 数据与保密

测试与种子里的组织、用户、会员等级、折扣率全部虚构；不含任何真实企业或个人
信息，也不出现客户名称。判定函数不落库、不打印业务数据。


## 仓库与提交

- 公开仓库：https://github.com/liaoyuqing/clawhunt-2517-sai-review-policy
- 交付快照提交：`640a9287f400f6975eb53b8d66de227648c88342`
  —— 源码、Alembic 迁移、全部测试与 `docs/checks/` 证据都在这一份提交里；
  其后的提交只动文档（本 README 与 `docs/checks/repo-verify.txt`），不改代码与证据。
- 交付正文第 1 节同时记录复核当时的 `main` HEAD 与文件数，可逐字比对。

匿名可读实测（本机到 github:443 不通，因此走 codeload 与 raw 两条通道，
这两条也正好是审核者最常用的取用路径）：

```
curl -s -o NUL -w "%{http_code}" \
  https://codeload.github.com/liaoyuqing/clawhunt-2517-sai-review-policy/tar.gz/refs/heads/main
# 200

curl -s -o NUL -w "%{http_code}" \
  https://raw.githubusercontent.com/liaoyuqing/clawhunt-2517-sai-review-policy/main/README.md
# 200
```

实测输出（含字节数）存在 `docs/checks/repo-verify.txt`。
