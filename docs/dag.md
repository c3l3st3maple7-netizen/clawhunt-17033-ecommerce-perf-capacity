# 里程碑拆解与依赖图 · #17033

## 依赖图（Mermaid）

```mermaid
graph TD
  M1["M1 环境与表结构骨架<br/>check_env.py + validate_structure.py"]
  M2["M2 乐观锁库存扣减防超卖<br/>pytest -k 'reserve or oversell or cas'"]
  M3["M3 支付与过期占位回收<br/>pytest -k 'pay or expire or release'"]
  M4["M4 用户滑窗限购<br/>pytest -k 'limiter or rate'"]
  M5["M5 并发估算与过载降级<br/>pytest -k 'concurrency or shed or priority'"]
  M6["M6 判分测试、变异、审计与文档<br/>sh scripts/run.sh"]
  M1 --> M2
  M2 --> M3
  M1 --> M4
  M1 --> M5
  M3 --> M6
  M4 --> M6
  M5 --> M6
```

## 里程碑与检查点

| 里程碑 | 依赖 | 检查点 | 检查命令 | 估算（分钟） |
|---|---|---|---|---|
| M1 环境与表结构骨架 | — | Python ≥ 3.12、SQLite ≥ 3.35、任务包文件齐全；task.yaml / instruction.md / validate_structure.py 通过；init_db 幂等建 `skus` / `orders` / `idx_orders_status` 且列序一致 | `python3 environment/check_env.py && python3 scripts/validate_structure.py` | 90 |
| M2 乐观锁库存扣减防超卖 | M1 | CAS 重试最多 50 次（第 50 次成功允许、50 次冲突 `CASExhausted`）；陈旧版本被拒并重试；`OutOfStock` / `DuplicateOrder` / `UnknownSku`；并发 8 线程不超卖；插入失败回滚库存；bool/NaN/Inf/空串校验 | `python3 -m pytest tests/test_outputs.py -k 'reserve or oversell or cas' -q` | 90 |
| M3 支付与过期占位回收 | M2 | `now >= expires_at`（含等号）`OrderExpired` 且保持 `RESERVED`；非 `RESERVED` 先抛 `InvalidTransition`；`release_expired` 按 `order_id` 升序、`expires_at <= now` 含等号、逐单 `version+1`、幂等、`PAID` 不回收、中途异常整体回滚 | `python3 -m pytest tests/test_outputs.py -k 'pay or expire or release' -q` | 90 |
| M4 用户滑窗限购 | M1 | 窗口内第 `limit+1` 次拒绝并给 `retry_after_ms`（`ceil(round(ms,6))` 且 ≥1、取 `min(entries)`）；放行时刻 `t` 在 `now = t + window_sec` 离开窗口；被拒调用不延长窗口；滚动恢复；用户隔离；`limit`/`window` 校验 | `python3 -m pytest tests/test_outputs.py -k 'limiter or rate' -q` | 90 |
| M5 并发估算与过载降级 | M1 | `required_concurrency` 公式 `ceil(round(raw,9))` 且最少 1、`rps=0` → 1、`headroom ∈ (0,1]` 与 NaN/Inf/bool 校验；`shed_load` 优先级降序 seq 升序稳定排序、未超载保持输入顺序、超载后 accepted/dropped 各自按排名顺序、capacity 与请求字段校验 | `python3 -m pytest tests/test_outputs.py -k 'concurrency or shed or priority' -q` | 90 |
| M6 判分测试、变异、审计与文档 | M3, M4, M5 | 空提交失败、参考解 46 条全通过、50/50 变异被杀、ruff/mypy 0、模型试做与反作弊审计 completed/passed | `sh scripts/run.sh` | 150 |

依赖边（7 条）：M1→M2, M2→M3, M1→M4, M1→M5, M3→M6, M4→M6, M5→M6（与 `milestones.json` 的 `edges` 一致）。

## 遥测记录

`scripts/run_milestones.py` 按拓扑序回放每个里程碑的检查命令，并写出 `docs/run-telemetry.jsonl`；
每行包含 `milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`
（另附 `check`, `exit_code`, `duration_ms`, `mode`）。回放为确定性 shell / pytest 工作，不调用 LLM，
因此 token 与 turn 计数为 0；`wait_ms` 记录检查前的外部等待（回放无等待，为 0）；
`started_at` / `finished_at` / `timestamp` 为真实 UTC 时间戳，`duration_ms` 为实测耗时。
