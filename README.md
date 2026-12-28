# Harbor 任务环境 · #17033 电商大促下单容量工程：库存乐观锁防超卖、用户滑窗限购、占位过期回收与过载降级

- 类型：性能与容量工程 · 领域：电商交易 · 难度：expert · 超长程（Ultra Long Horizon，估算 18h / 72h 窗口）
- 运行时：Python 3.12.16 + SQLite（标准库 `sqlite3` 单文件），**无网络、无第三方运行期依赖**
- 入口：`sh scripts/run.sh`（版本 → 结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → 参考解 pytest -v → ruff → mypy）

## 目录（1:1 文件清单）

| 路径 | 说明 |
|---|---|
| `task.yaml` | Harbor 任务定义（id=17033、expert、harbor、grading 开关） |
| `instruction.md` | 完整任务说明（背景、逐字公共 API 与常量、2 张表 DDL、校验规则、占位/支付/回收、滑窗限购、容量估算与降级、边界与判分） |
| `milestones.json` | 6 个里程碑拆解、`depends_on` + 显式 `edges`（7 条）、每里程碑检查点/检查命令、遥测字段与 `log_path` |
| `docs/dag.md` | 依赖图（Mermaid）+ 里程碑检查点表 + 遥测说明 |
| `environment/README.md` | 运行时/网络/依赖说明与复现步骤 |
| `environment/requirements-dev.txt` | 仅判分工具：`pytest>=8`、`ruff>=0.5`、`mypy>=1.10`、`PyYAML>=6.0` |
| `environment/check_env.py` | 运行时自检（Python ≥ 3.12、sqlite ≥ 3.35、关键文件与判分工具齐全） |
| `starter/app/{__init__,commerce_capacity}.py` | 空提交骨架（192 字节 `NotImplementedError` 桩） |
| `solution/solve.sh` + `solution/app/{__init__,commerce_capacity}.py` | 参考解注入脚本与完整参考实现 |
| `tests/test_outputs.py` | 判分测试（46 条：12 条包级检查 + 34 条行为/边界/对抗性用例，含禁网夹具） |
| `scripts/run.sh` | 一键 gates（`100755`），结果写入 `docs/test-results.txt`（已脱敏绝对路径） |
| `scripts/validate_structure.py` | 结构/DAG/遥测/审计/许可/变异/确定性/参数化 SQL/输入守卫静态校验 |
| `scripts/mutation_check.py` | 变异测试：50 个语义变异体全部被杀 → `docs/mutation_report.json` |
| `scripts/run_milestones.py` | 按拓扑序回放里程碑检查并写 `docs/run-telemetry.jsonl` |
| `docs/SOURCES.md` / `docs/PROVENANCE.md` / `LICENSE` | 来源与授权说明、可追溯与对抗性 QA 加固记录、授权全文 |
| `docs/audit_record.json` / `docs/model-trial.md` / `docs/anti-cheat-audit.md` | 模型试做（completed/passed）与反作弊审计（7 项 pass） |
| `docs/test-results.txt` / `docs/mutation_report.json` / `docs/run-telemetry.jsonl` | 实测产物（每次 gate 重新生成） |
| `.github/workflows/ci.yml` | GitHub Actions：Python 3.12 上跑 `check_env.py` + `sh scripts/run.sh` + 遥测回放 |
| `.gitignore` | 排除缓存、venv、试做目录、临时 DB |

## 复现（干净环境）

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -r environment/requirements-dev.txt
python environment/check_env.py
sh scripts/run.sh
python3 scripts/run_milestones.py
```

## 实测结果（Python 3.12.16，见 `docs/test-results.txt`）

- 结构校验：`ok: true`（6 milestones / 7 dag_edges / acyclic / telemetry_rows 6 / mutants 50）
- 空提交：退出码非 0 — `34 failed, 12 passed`（starter 桩全部行为用例报错）
- 参考解：`46 passed`
- 变异测试：**50/50 killed，kill_rate 1.0**
- `ruff`：`All checks passed!` · `mypy`：`Success: no issues found in 2 source files`
- 模型试做（洁净室，仅依据 `instruction.md` + `starter/`）：`46 passed`（303 行，tokens 估算 in 2895 / out 2491，见 `docs/audit_record.json`）

## 验收标准（AC）1:1 对照

| # | 验收标准 | 交付物 / 机制 | 测试 / 证据 |
|---|---|---|---|
| 1 | 一个 Harbor 任务环境「电商交易·性能与容量工程」：任务说明、环境、参考解、判分测试齐全，环境可稳定复现 | `task.yaml`、`instruction.md`、`environment/`、`solution/`、`tests/`、`scripts/run.sh`（100755） | `test_task_yaml_and_layout`、`test_environment_manifest`、`test_instruction_documents_public_api`；`sh scripts/run.sh` 退出 0 |
| 2 | 参考解通过判分，空提交不通过 | `solution/solve.sh` 注入参考实现；starter 为 `NotImplementedError` 桩 | `scripts/run.sh` 第 2/7 步（空提交 34 failed, 12 passed，exit 1）与第 5/7 步（参考解 46 passed） |
| 3 | 测试经变异测试验证并附结果 | `scripts/mutation_check.py` 50 个语义变异体 → `docs/mutation_report.json`（含每个变异体失败用例） | `test_mutation_report`（mutants 50, killed 50, kill_rate 1.0） |
| 4 | 附里程碑拆解、依赖图、各里程碑检查点 | `milestones.json`（6 里程碑 + 7 条显式 `edges`）、`docs/dag.md`（Mermaid）、`docs/run-telemetry.jsonl`（6 行 8 字段） | `test_milestones_dag`、`test_telemetry_records`、`scripts/run_milestones.py` 6/6 exit 0 |
| 5 | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md` | `test_audit_record_schema`（completed/passed、tokens、7 项检查全 pass） |
| 6 | 附来源与授权说明 | `docs/SOURCES.md`、`docs/PROVENANCE.md`、`LICENSE` | `test_sources_license`（原创/AI 训练/授权/许可/不含任何真实生产数据；LICENSE 含 AI training/evaluation/modify/redistribute） |

## 任务实现摘要（参考解 · `app/commerce_capacity.py`）

- 表：`skus(sku_id PK, stock CHECK>=0, version DEFAULT 0)`、`orders(order_id PK, sku_id, user_id, qty, status, created_at, expires_at)`、索引 `idx_orders_status(orders.status)`（`init_db` 幂等 `CREATE TABLE IF NOT EXISTS`；全部 SQL 参数化）。
- 校验：`_require_id`（非空 `str`，`strip()` 后非空）/ `_require_int`（`bool` 不算整数）/ `_require_number`（`math.isfinite`，拒绝 NaN/Inf）；所有写函数异常时 `conn.rollback()` 后重抛。
- `add_sku`：`stock >= 0`（0 合法）、重复 SKU → `ValueError`、`version = 0`。`get_order`：未知 → `UnknownOrder`。
- `reserve`：校验顺序 id → qty(>0) → now/hold_sec(有限, hold>0) → `DuplicateOrder` → CAS 循环最多 `MAX_CAS_RETRIES=50` 次：查 `stock,version`（未知 SKU → `UnknownSku`；`stock < qty` → `OutOfStock`）、`UPDATE skus SET stock = stock - ?, version = version + 1 WHERE sku_id = ? AND version = ? AND stock >= ?`，rowcount 0 则 `rollback` 重试；成功插入 `RESERVED`（`created_at=now`、`expires_at=now+hold_sec`）并返回 `Order`；耗尽抛 `CASExhausted`；插入异常回滚（主键冲突转 `DuplicateOrder`）。
- `pay`：未知 → `UnknownOrder`；非 `RESERVED` → `InvalidTransition`（优先于过期）；`now >= expires_at` → `OrderExpired`（含等号，保持 `RESERVED`）；否则 `UPDATE ... AND status='RESERVED'` → `PAID`。
- `release_expired`：`RESERVED` 且 `expires_at <= now`，按 `order_id` 升序逐单置 `EXPIRED` 并 `stock += qty, version += 1`，返回升序列表；二次调用 `[]` 且零变化；中途异常整体回滚。
- `UserRateLimiter(limit, window_sec)`：滑动日志，`cutoff = now - window_sec`，保留 `t > cutoff`；`len >= limit` → `(False, max(1, ceil(round((min(entries)+window-now)*1000, 6))))`，被拒调用不入日志；否则追加并 `(True, 0)`。
- `required_concurrency`：`rps=0 → 1`；否则 `max(1, ceil(round(rps * (latency/1000) / headroom, 9)))`；校验 `rps >= 0`、`latency > 0`、`0 < headroom <= 1`。
- `shed_load`：校验 capacity（int>0）与每条请求（mapping、`id` 非空 str、`priority`/`seq` int）；`len <= capacity` 按输入顺序全部接收；否则按 `(priority 降序, seq 升序)` 稳定排序后前 `capacity` 条为 accepted、其余为 dropped（各自按排名顺序）。

## 已知范围与限制

- 本任务为离线环境（SQLite 单文件、无网络），不含真实支付网关、消息队列或分布式锁；并发安全依赖 SQLite 事务语义（测试以 8 线程 + WAL 文件库验证），未考核多进程写竞争与跨节点分布式锁。
- 仅提供 Python 3.12 目标环境（CI 与本地均为 3.12.x）。
- `UserRateLimiter` 为进程内滑窗（内存字典），不跨进程持久化；`now` 非单调时的语义已按 `min(entries)` 写死在题面。
- 模型试做由任务作者同系列模型在隔离目录完成，非第三方盲测；token 数为字符数估算。
