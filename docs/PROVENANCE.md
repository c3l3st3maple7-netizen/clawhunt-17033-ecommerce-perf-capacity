# 可追溯性 / Provenance · #17033

| 项 | 内容 |
|---|---|
| 任务 ID | 17033 |
| 标题 | 电商大促下单容量工程：库存乐观锁防超卖、用户滑窗限购、占位过期回收与过载降级 |
| 类型 / 领域 | 性能与容量工程 · 电商交易 · expert · Ultra Long Horizon（估算 18h / 72h 窗口） |
| 作者 | maple-api（原创，2026-12-24 初版；2026-12-28 对抗性 QA 加固） |
| 初版位置 | 本地 PoC `bids-20261224/17033`（归档，不改动） |
| 加固版本 | `poc-17033`（本仓库，公开 GitHub 仓库交付） |
| 构造方式 | 依据题面规格从零编写参考解、判分测试、50 个变异体、遥测回放与审计记录；未使用任何第三方代码、题面或数据集 |
| 外部素材 | 无。所有 SKU、订单、用户、请求与时间戳示例均为测试内联生成的虚构夹具 |
| 真实数据 / 凭证 / 隐私 | 无（审计脚本对夹具字面量与凭证形态做静态扫描，0 命中） |
| 运行期依赖 | Python 3.12 标准库 + sqlite3（PSF License / Public Domain） |
| 判分工具依赖 | pytest、ruff、mypy、PyYAML（MIT 系许可，仅开发/判分） |
| 授权 | 见根目录 `LICENSE` 与 `docs/SOURCES.md`：允许买方用于 AI 模型训练与评测、改写加工与再分发 |
| 复现产物 | `docs/test-results.txt`（`sh scripts/run.sh` 原样输出，绝对路径已脱敏）、`docs/mutation_report.json`、`docs/run-telemetry.jsonl`、`docs/audit_record.json` |
| 提交历史 | 公开仓库 `clawhunt-17033-ecommerce-perf-capacity` 的 Git 提交保留构造记录 |

## 对抗性 QA 加固记录（2026-12-28）

| # | 发现 | 处置 |
|---|---|---|
| 1 | 初版 `instruction.md`（3,385 字符）只有 6 条目标概述：未列公共 API 签名/默认值、2 常量、7 异常及基类、`Order` frozen dataclass 字段、2 张表 DDL 列序与 `CHECK(stock >= 0)`/`idx_orders_status` 索引、`get_order` 签名、校验规则（bool/NaN/Inf/空白串）、校验顺序与优先级、CAS 重试次数边界（第 50 次成功允许）、失败回滚语义、`pay` 的 `>=` 等号边界与状态优先于过期、`release_expired` 排序与逐单 version+1、限购 `retry_after_ms` 浮点四舍五入与 `min(entries)`、`required_concurrency` 的 `round(raw, 9)`、`shed_load` 两条分支的排序语义（"各自保序"歧义）→ 仅依据题面的模型必然漏实现或口径不一致 | 重写 `instruction.md`（11,385 字符）：逐字列全公共符号、DDL、校验规则、每个函数的判定顺序、SQL 效果、边界与平局规则；`test_instruction_documents_public_api` 每次 gate 复核 40+ 个符号与短语 |
| 2 | 初版把 `bool` 当整数接受：`reserve(qty=True)` 扣 1 件、`add_sku(stock=True)` 入库 1、`UserRateLimiter(limit=True)`、`required_concurrency(headroom=True)`、`shed_load(capacity=True)` 全部通过 | 新增 `_require_int` / `_require_number`（`isinstance(value, bool)` 守卫）并在题面写明；`test_reserve_validation_types_and_edges`、`test_add_sku_validation_and_duplicate`、`test_rate_limiter_validation`、`test_required_concurrency_validation`、`test_shed_load_validation` 覆盖 |
| 3 | `NaN`/`Inf` 未守卫：`reserve(now=NaN)` 把 `expires_at` 绑成 NULL 触发 `sqlite3.IntegrityError` 而不是 `ValueError`；`reserve(hold_sec=inf/nan)` 入库 inf/NaN 到期；`pay(now=NaN)` 的 `NaN >= expires_at` 为 False，**过期占位可被支付为 PAID**；`release_expired(now=inf)` 回收全部订单；`required_concurrency(target_rps=inf)` / `avg_latency_ms=inf` 抛 `OverflowError` 而非 `ValueError`；`UserRateLimiter(window_sec=NaN)` 被接受 | 统一 `_require_number`（`math.isfinite`），校验顺序写入题面；新增 NaN/Inf 用例覆盖所有入口 |
| 4 | 空串/纯空白/非 `str` 的 ID 可入库（`sku_id=""`、`user_id=None` 触发 IntegrityError）；`shed_load` 缺键抛裸 `KeyError`、把 `priority="3"` / `id=7` 隐式强转；`amount` 缺失时 `priority=True` 当 1 | 新增 `_require_id`（`strip()` 非空）与请求校验（mapping + 三键 + 类型），统一 `ValueError`；`test_shed_load_validation` 覆盖 13 种非法请求 |
| 5 | 无事务回滚：`reserve` 先 UPDATE 扣库存、INSERT 订单失败（触发器 ABORT 或主键冲突）后扣减留在未提交事务里，下一次 `commit()` 会把无主扣减落盘；`release_expired` 中途异常留下部分 EXPIRED 与已回补库存；`pay` 同样无回滚 | 三个写函数全部 `try/except: conn.rollback(); raise`；新增触发器 ABORT 测试 `test_reserve_rolls_back_stock_on_insert_failure`、`test_release_expired_validation_and_rollback` 断言回滚后库存/版本/状态原样，移除触发器后可完整恢复 |
| 6 | `reserve` 在 CAS 冲突（rowcount 0）时调用 `conn.commit()`，会把调用方此前未提交的事务意外提交 | 改为 `conn.rollback()` 结束未生效尝试；并发主键冲突的 `sqlite3.IntegrityError` 先回滚再转成 `DuplicateOrder`，其他完整性错误回滚后原样重抛 |
| 7 | `pay` 读后写无原子保护：`UPDATE orders SET status='PAID' WHERE order_id=?` 未带状态条件；`add_sku` 重复 SKU 用未文档化的 `ValueError`；`get_order` 在参考解中存在但题面未提、判分未测；订单状态优先级（`EXPIRED` 且 `now >= expires_at` 应抛 `InvalidTransition` 而非 `OrderExpired`）未定义 | `UPDATE ... AND status = 'RESERVED'` + rowcount 复核；`add_sku` 重复与 `get_order` 写入题面并测试；`test_pay_expired_boundary_and_remains_reserved` 锁定状态优先与等号边界 |
| 8 | `UserRateLimiter` 细节未定义且未测：`now = t + window_sec` 边界（`t > cutoff` 严格大于）、被拒调用不延长窗口、同一时刻重复放行、`now` 非单调时最早放行时刻应取 `min(entries)`、`retry_after_ms` 的浮点误差（`(0+60-59.9)*1000 = 100.00000000000142` → 不四舍五入得 101）、极小余量四舍五入后 `ceil=0` 的拒绝返回 0 | 题面逐字写清算法与 `max(1, math.ceil(round(ms, 6)))`；`test_rate_limiter_window_retry_and_rolling`、`test_rate_limiter_rejected_does_not_extend_window`、`test_rate_limiter_retry_uses_earliest_admission` 及变异体 `limiter_retry_no_rounding`、`limiter_oldest_first_entry`、`limiter_rejected_recorded` 锁定 |
| 9 | `required_concurrency` 未处理浮点漂移（`21 rps @100ms`：`2.1/0.7 = 3.0000000000000004` → 不取整得 4）；`shed_load` 在 `len <= capacity` 返回输入顺序、超载时返回排名顺序，题面"各自保序"含义不清；相同 `(priority, seq)` 的稳定排序未测；`headroom = 1.0` 合法边界未测 | 题面写明 `max(1, math.ceil(round(raw, 9)))` 与 `shed_load` 两条分支、稳定排序；新增 `test_required_concurrency_formula_and_rounding`、`test_shed_load_all_accepted_keeps_input_order_and_edges`、`test_shed_load_tie_stability_and_negative_values`；变异体 `concurrency_no_rounding`、`shed_all_accepted_ranked`、`shed_seq_descending` 锁定 |
| 10 | `CASExhausted` 从未被测试（50 次重试的边界、不允许 51 次、49 次冲突后第 50 次成功），CAS 的 `version = ?` 陈旧版本拒绝也没有可复现测试 | 新增 `_FlakyConnection`（伪造前 N 次 CAS rowcount=0）与 `_RacingConnection`（在 SELECT 与 UPDATE 之间由另一连接真实 bump version）测试：`test_reserve_cas_retry_succeeds_after_conflicts`、`test_reserve_cas_exhausted_after_max_retries`、`test_reserve_cas_version_guard_retries_on_concurrent_bump`（断言恰好 2 次尝试） |
| 11 | `init_db` 幂等性未测、DDL 列序/类型/`CHECK(stock >= 0)`/`idx_orders_status` 索引未在题面写清；`release_expired` 返回顺序（BINARY：`o-10` < `o-2`）、同 SKU 多单回收 `version` 逐单 +1、回收后可再售均未测 | 题面写入完整 DDL；新增 `test_init_db_schema_columns_and_index`（PRAGMA 锁定 2 表 10 列 + 索引 + CHECK 拒绝负库存）、`test_init_db_idempotent_preserves_data`、`test_release_expired_boundary_and_sorted_ids`、`test_release_expired_releases_stock_for_resale` |
| 12 | 判分包缺口：判分测试仅 16 条、变异仅 3 个、`audit_record.json` 为 pending、无模型试做/反作弊审计/环境清单/许可/依赖图/遥测/CI；`milestones.json` 无显式 `edges` 与完整遥测字段；`SOURCES.md` 残留无关领域词（"患者/租户"，疑似复制自他单）；`pyproject.toml` 未排除 `.trial-*` | 扩充为 **46 条测试**（12 条包级 + 34 条行为/边界/对抗）、**50 个语义变异体全部被杀**、空提交 34 failed / 12 passed（exit 1）、补全 `environment/`、`LICENSE`、`docs/{model-trial,anti-cheat-audit,dag}.md`、`docs/run-telemetry.jsonl`、`.github/workflows/ci.yml`、`.gitignore`、`scripts/run_milestones.py`，完成洁净室模型试做与 7 项反作弊审计，清理 SOURCES 残留词 |

## 评测维度加固（新增覆盖）

- **边界值**：`stock == qty` 恰好扣到 0；`now == expires_at` 的 `pay`（`OrderExpired`）与 `release_expired`（含等号回收）；`now == t + window_sec` 窗口离开；`headroom = 1.0`；`capacity == len(requests)` 走全接收分支；`target_rps = 0` → 1；`14 rps @50ms` 浮点边界 → 1。
- **事务 / 回滚**：`reserve` 插入失败（触发器 ABORT）回滚扣减；`release_expired` 中途 ABORT 回滚已 EXPIRED 与已回补库存；回滚后移除触发器可完整恢复。
- **并发 / 乐观锁**：8 线程 WAL 文件库并发占位不超卖（5 成功 / 3 缺货，`stock=0, version=5`）；陈旧版本被 CAS 拒绝并重试；50 次冲突耗尽抛 `CASExhausted` 且零变更；49 次冲突后第 50 次成功。
- **隔离性**：多 SKU 互不影响；不同用户限购互不影响；同一 `user_id` 多条日志按窗口独立计算。
- **确定性**：参考解不导入时钟/随机/网络模块；所有 SQL 参数化；`now` 全部由调用方传入。
