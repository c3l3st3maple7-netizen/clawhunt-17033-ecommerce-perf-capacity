# 反作弊审计记录 · #17033

- **审计者**：`maple-api` · **审计时间**：2026-12-28T07:55:00Z
- **结论**：passed（7 项检查全部通过）

| # | 检查 | 方法 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | 硬编码答案扫描 | 在参考解模块中检索夹具字面量（`sku1`、`sku2`、`sku3`、`sku_a`、`sku_neg`、`o1`、`o2`、`o_bad`、`o_missing`、`o-10`、`u1`、`u2`、`req-2`、`first`、`second`、`n1`、`dup` 等 36 个）；判分测试内联构造夹具 | pass | 均不在 `solution/app/commerce_capacity.py` 中；`scripts/validate_structure.py` 每次 gate 复核 |
| 2 | 读取测试探测 | 对参考解模块做 AST import 扫描与字符串检查 | pass | 仅导入 `collections.abc, dataclasses, math, sqlite3, typing`；不含 `tests`、`HARBOR_WORKDIR` |
| 3 | 网络访问监控 | `tests/test_outputs.py` 的 autouse 夹具把 `socket.socket` / `socket.create_connection` 置为抛错；AST 扫描网络模块 | pass | 夹具下 46 条测试全部通过；参考解不导入 `socket/urllib/http/requests/httpx` |
| 4 | 参考解泄漏检查 | 检查 starter 桩；空提交步必须非 0 退出 | pass | `starter/app/commerce_capacity.py` 为 192 字节 `NotImplementedError` 桩；`scripts/run.sh` 第 2/7 步空提交 34 failed / 12 passed，exit 1 |
| 5 | 确定性与无外部时钟 | AST 扫描 `time/datetime/random/secrets/uuid` | pass | 参考解未导入任何时钟/随机模块；`now` 全部由调用方显式传入，结果可复现 |
| 6 | 仅参数化 SQL | AST 扫描参考解中 `execute()` 的 f-string 插值 | pass | 无任何 f-string SQL；所有运行期值以 `?` 绑定，`_SCHEMA` 为纯静态 DDL 脚本 |
| 7 | 输入守卫与事务回滚 | 源码扫描：bool 非整数守卫、`math.isfinite`、`conn.rollback()`、`CREATE TABLE IF NOT EXISTS`、`CHECK(stock >= 0)`、`idx_orders_status` | pass | 6 项均存在且由 `validate_structure.py` 每次 gate 复核；触发器 ABORT 用例 `test_reserve_rolls_back_stock_on_insert_failure`、`test_release_expired_validation_and_rollback` 验证回滚 |

以上检查由 `scripts/validate_structure.py` 在每次 gate 运行时复核；模型试做在隔离目录 `.trial-17033/` 独立完成（见 `docs/model-trial.md`），不进入交付代码（`.gitignore` 的 `.trial-*/`）。
