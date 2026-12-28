# 任务：电商大促下单容量工程：库存乐观锁防超卖、用户滑窗限购、占位过期回收与过载降级

## 背景

大促秒杀时同一 SKU 被上千请求同时扣减：余额检查与扣减分成两步，超卖了几十件；同一用户反复下单把库存占满，未支付订单一直占着库存不释放；容量该配多少并发也说不清，过载时又不分会员等级一刀切拒绝。团队需要一个可复现的容量工程环境，用来考核「库存乐观锁防超卖 → 占位过期回收 → 用户滑窗限购 → 容量估算与过载降级」的完整闭环。

你需要实现一个 Python 模块 `app/commerce_capacity.py`，对 SQLite 单文件电商库存库（`skus` / `orders`）执行乐观锁库存扣减、支付与占位过期回收，并提供内存滑窗限购器、并发数估算与过载降级函数。所有时间戳均为 Unix 秒（float，时区无关），所有当前时间由调用方以 `now` 显式传入（实现不得读取系统时钟）。

## 运行环境与约定

- Python 3.12（判分与 CI 实测 3.12.16），仅使用标准库与 `sqlite3`（SQLite，实测 3.46.1）；**无网络访问**，无任何第三方运行期 SDK。
- 判分命令：`HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v`，其中 `HARBOR_WORKDIR` 指向提交根目录，提交根目录下必须有 `app/__init__.py` 与 `app/commerce_capacity.py`。
- 所有数据库写入使用参数化 SQL（`?` 占位符），不得拼接运行期值。
- 运行期配置只读环境变量，代码内不得出现任何真实凭证、真实个人数据或生产数据。
- 实现必须是确定性的：不导入 `time`、`datetime`、`random`、`secrets`、`uuid`，不访问网络。
- 判分测试使用 `pytest`、`ruff`、`mypy`（`line-length = 120`，`target-version = py312`，`check_untyped_defs = true`，`no_implicit_optional = true`）。
- 判分测试用 autouse 夹具禁用 `socket.socket` / `socket.create_connection`，任何网络访问都会使测试失败。

## 公共 API（逐字精确）

### 常量

| 名称 | 值 | 含义 |
|---|---|---|
| `MAX_CAS_RETRIES` | `50` | 乐观锁 CAS 更新循环的最大尝试次数 |
| `DEFAULT_HOLD_SEC` | `300.0` | `reserve` 的默认占位时长（秒） |

常量必须以如下字面值在模块顶层导出：`MAX_CAS_RETRIES = 50`、`DEFAULT_HOLD_SEC = 300.0`。

### 异常（基类必须一致）

| 异常 | 基类 | 触发条件 |
|---|---|---|
| `UnknownSku` | `KeyError` | 操作引用了不存在的 `sku_id` |
| `UnknownOrder` | `KeyError` | 操作引用了不存在的 `order_id` |
| `OutOfStock` | `ValueError` | 当前库存 `stock < qty`，无法占位 |
| `DuplicateOrder` | `ValueError` | `order_id` 已被使用 |
| `InvalidTransition` | `ValueError` | 订单状态不允许该动作（例如对非 `RESERVED` 订单调用 `pay`） |
| `OrderExpired` | `ValueError` | 对 `RESERVED` 订单在 `now >= expires_at` 时调用 `pay` |
| `CASExhausted` | `RuntimeError` | 乐观锁重试 `MAX_CAS_RETRIES` 次仍无法提交更新 |

### 数据结构（`@dataclass(frozen=True)`）

- `Order`：字段按下列顺序逐字一致，全部只读（对字段赋值抛 `dataclasses.FrozenInstanceError`）：
  `order_id: str`、`sku_id: str`、`user_id: str`、`qty: int`、`status: str`、`created_at: float`、`expires_at: float`。

### 函数签名（默认值与参数名逐字一致）

```python
init_db(conn: sqlite3.Connection) -> None
add_sku(conn: sqlite3.Connection, sku_id: str, stock: int) -> None
get_order(conn: sqlite3.Connection, order_id: str) -> Order
reserve(conn: sqlite3.Connection, order_id: str, sku_id: str, user_id: str, qty: int,
        now: float, hold_sec: float = DEFAULT_HOLD_SEC) -> Order
pay(conn: sqlite3.Connection, order_id: str, now: float) -> Order
release_expired(conn: sqlite3.Connection, now: float) -> list[str]
required_concurrency(target_rps: float, avg_latency_ms: float, headroom: float = 0.7) -> int
shed_load(requests: list[dict[str, Any]], capacity: int) -> tuple[list[str], list[str]]
```

```python
class UserRateLimiter:
    def __init__(self, limit: int, window_sec: float) -> None: ...
    def allow(self, user_id: str, now: float) -> tuple[bool, int]: ...
```

订单状态字面量只有三种：`RESERVED`（已占位）、`PAID`（已支付）、`EXPIRED`（占位过期已回收）。写入数据库的状态字符串必须与这三个字面量逐字一致。

## 表结构（`init_db(conn)` 幂等建表）

```sql
CREATE TABLE IF NOT EXISTS skus (
    sku_id TEXT PRIMARY KEY,
    stock INTEGER NOT NULL CHECK(stock >= 0),
    version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    sku_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    qty INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
```

- 表名、列名、列序、类型、`PRIMARY KEY`、`NOT NULL`、`CHECK(stock >= 0)`、`DEFAULT 0` 必须与上表完全一致；索引名为 `idx_orders_status`，建在 `orders(status)` 上。
- `init_db` 必须**幂等**：重复调用不报错、不清空既有数据，结束后提交事务（`conn.commit()`）。
- `skus.version` 初始为 `0`，每次成功扣减或回补库存时 `+1`。

## 输入校验公共规则

以下三种校验辅助规则适用于所有公共函数与 `UserRateLimiter.allow`；校验失败一律抛 `ValueError`（专用异常 `UnknownSku` / `UnknownOrder` / `OutOfStock` / `DuplicateOrder` / `InvalidTransition` / `OrderExpired` / `CASExhausted` 除外）：

- **非空字符串**：必须是 `str`，且 `strip()` 后非空（`""`、`"   "` 一律拒绝；`None`、数字等非 `str` 也拒绝）。适用于 `sku_id`、`order_id`、`user_id` 以及 `shed_load` 每条请求的 `id`。
- **整数**：必须是 `int` 且**不是 `bool`**（`True`/`False` 一律拒绝；`1.5`、`"1"`、`None` 拒绝）。适用于 `stock`、`qty`、`limit`、`capacity`、请求的 `priority` 与 `seq`。
- **有限数字**：必须是 `int` 或 `float`（**不是 `bool`**），且 `math.isfinite(...)` 为真；`NaN`、`Inf`、`-Inf` 一律拒绝。适用于 `now`、`hold_sec`、`window_sec`、`target_rps`、`avg_latency_ms`、`headroom`。
- **事务**：所有会写库的公共函数在成功路径上以 `conn.commit()` 结束；中途抛出任何异常时必须 `conn.rollback()` 后重新抛出，不得留下半完成写入（例如已扣库存但未插入订单）。

## 目标 1：建表、加 SKU 与查订单

### 1.1 `add_sku(conn, sku_id, stock)`

校验顺序（从上到下）：

1. `sku_id` 非空字符串，否则 `ValueError`；
2. `stock` 整数且 `>= 0`，否则 `ValueError`（`stock = 0` 合法，表示已售罄）；
3. `sku_id` 已存在则抛 `ValueError`（重复 SKU 用 `ValueError`，不新增异常类型）；
4. 插入 `(sku_id, stock, version=0)` 并 `conn.commit()`。

### 1.2 `get_order(conn, order_id) -> Order`

校验 `order_id` 非空字符串，否则 `ValueError`；查询不到抛 `UnknownOrder(order_id)`；否则按 `Order` 上定义把列转成正确类型返回（`qty`、`order_id`、`sku_id`、`user_id`、`status` 为 `str`/`int`，`created_at`、`expires_at` 为 `float`）。只读。

## 目标 2：乐观锁占位 `reserve(conn, order_id, sku_id, user_id, qty, now, hold_sec=DEFAULT_HOLD_SEC) -> Order`

校验顺序（从上到下，任何一步失败都不得修改数据库）：

1. `order_id`、`sku_id`、`user_id` 均为非空字符串，否则 `ValueError`；
2. `qty` 为整数且 `> 0`，否则 `ValueError`（`qty = 0`、负数、`True` 均拒绝）；
3. `now` 为有限数字，否则 `ValueError`；
4. `hold_sec` 为有限数字且 `> 0`，否则 `ValueError`（`hold_sec = 0`、负数、`NaN`、`Inf` 均拒绝）；
5. `order_id` 已存在于 `orders`（不论其状态是 `RESERVED`、`PAID` 还是 `EXPIRED`）则抛 `DuplicateOrder(order_id)`；
6. 计算 `expires_at = now + hold_sec`（只算一次，重试期间不变）。

之后进入乐观锁循环，**最多 `MAX_CAS_RETRIES`（50）次尝试**；每次尝试：

- 读取 `SELECT stock, version FROM skus WHERE sku_id = ?`：
  - 无此行 → 抛 `UnknownSku(sku_id)`；
  - `stock < qty` → 抛 `OutOfStock`（库存恰好等于 `qty` 时允许扣减到 0，不算缺货）；
- 执行 CAS 更新（必须带版本号条件）：
  ```sql
  UPDATE skus SET stock = stock - ?, version = version + 1
  WHERE sku_id = ? AND version = ? AND stock >= ?
  ```
  - 影响行数为 1 → 插入订单
    `INSERT INTO orders (order_id, sku_id, user_id, qty, status, created_at, expires_at) VALUES (?, ?, ?, ?, 'RESERVED', ?, ?)`
    （`created_at = now`，`expires_at = now + hold_sec`，`status = 'RESERVED'`），`conn.commit()`，返回 `get_order(conn, order_id)`；
  - 影响行数为 0（版本号已被其他连接改动，CAS 冲突）→ 结束本次尝试（释放/回滚本次未生效事务），进入下一次尝试。
- 50 次尝试全部冲突（均未生效）→ 抛 `CASExhausted`；此时 `skus` 与 `orders` 均不得有任何变化。

其它约定：

- 失败路径（`UnknownSku`、`OutOfStock`、`CASExhausted`）不得修改 `skus.stock`、`skus.version` 或新增任何 `orders` 行。
- 若插入订单时主键冲突（并发下同一 `order_id` 被另一连接抢先写入，SQLite 抛 `sqlite3.IntegrityError`）→ 回滚本次扣减并抛 `DuplicateOrder`；其他完整性错误（例如触发器 `ABORT`）回滚后原样重新抛出 `sqlite3.IntegrityError`。
- 同一 SKU 多次合法 `reserve` 时，每成功一次 `version` 恰好 `+1`，`stock` 恰好减去 `qty`；多个 SKU 互不影响。
- 并发（多连接、WAL 模式）下不得超卖：总成功件数不超过初始库存，最终 `stock >= 0`，`version` 等于成功次数，`orders` 中 `RESERVED` 行数等于成功次数。

## 目标 3：支付 `pay(conn, order_id, now) -> Order`

校验与判定顺序（从上到下）：

1. `order_id` 非空字符串，否则 `ValueError`；
2. `now` 有限数字，否则 `ValueError`（`NaN` 不得绕过过期判断）；
3. 订单不存在 → `UnknownOrder(order_id)`；
4. `status != 'RESERVED'`（即 `PAID` 或 `EXPIRED`）→ `InvalidTransition`（**即使 `now >= expires_at` 也先判状态，抛 `InvalidTransition` 而不是 `OrderExpired`**）；
5. `now >= expires_at` → `OrderExpired`（**含等号**：`now == expires_at` 即视为过期）；此时订单保持 `RESERVED` 不变，也不回补库存；
6. 否则把该订单 `status` 置为 `PAID`（`expires_at`、`created_at`、`qty` 等其余列不变），`conn.commit()`，返回更新后的 `Order`。

边界：`now < expires_at` 的最后一刻（例如 `expires_at=70.0`、`now=69.999`）仍可支付；`PAID` 订单不可重复支付（再次 `pay` 抛 `InvalidTransition`）。

## 目标 4：过期占位回收 `release_expired(conn, now) -> list[str]`

1. `now` 有限数字，否则 `ValueError`。
2. 选出所有 `status = 'RESERVED'` 且 `expires_at <= now`（**含等号**）的订单，按 `order_id` 升序处理（SQLite 默认 `BINARY` 排序，即 Python 字符串升序；`"o-10" < "o-2"`）。
3. 逐单处理：把该订单 `status` 置为 `EXPIRED`（只改状态，`expires_at` 不变），并把其 `qty` 加回对应 SKU：`UPDATE skus SET stock = stock + ?, version = version + 1 WHERE sku_id = ?`。同一 SKU 在一次调用中被回收多单时，`version` 每单 `+1`（共 `+n`）。
4. 返回本次实际被置为 `EXPIRED` 的 `order_id` 列表，**按 `order_id` 升序**；没有任何过期订单时返回 `[]`。
5. **幂等**：重复调用（相同或更晚的 `now`）返回 `[]`，`skus.stock`、`skus.version` 与订单状态均不再变化。
6. `PAID` 订单、未到期（`expires_at > now`）的 `RESERVED` 订单不受影响；`EXPIRED` 订单再次调用也不受影响。
7. 收回的库存可以被后续 `reserve` 再次占用。
8. 中途抛出异常时 `conn.rollback()` 并重新抛出：本次调用中已置 `EXPIRED` 的订单与已回补的库存全部回滚。

## 目标 5：用户滑窗限购 `UserRateLimiter(limit, window_sec)`

### 构造 `__init__(limit, window_sec)`

- `limit` 为整数（非 `bool`）且 `> 0`，否则 `ValueError`；
- `window_sec` 为有限数字（非 `bool`）且 `> 0`，否则 `ValueError`；
- 实例保存公开属性 `self.limit`（int）与 `self.window_sec`（float），以及按 `user_id` 隔离的内部滑窗日志。

### `allow(user_id, now) -> tuple[bool, int]`

- 校验：`user_id` 非空字符串、`now` 有限数字，否则 `ValueError`。
- 算法（逐字定义）：
  1. `cutoff = now - window_sec`；
  2. 取出该用户已有的放行时刻列表，**剔除 `t <= cutoff` 的记录**（即只保留 `t > cutoff`，严格大于：放行时刻 `t` 在 `now >= t + window_sec` 时离开窗口）；
  3. 若剩余条数 `>= limit` → 拒绝：**不**把本次 `now` 记入日志，把剔除后的列表写回，返回 `(False, retry_after_ms)`；
  4. 否则放行：把 `now` 追加进该用户列表并返回 `(True, 0)`。
- `retry_after_ms` 公式（`oldest` 为剩余记录中的**最小值** `min(entries)`，不是列表首元素；列表按调用顺序追加但 `now` 不要求单调）：
  ```
  retry_after_ms = max(1, math.ceil(round((oldest + window_sec - now) * 1000.0, 6)))
  ```
  结果恒为**正整数**（`int`）；先对毫秒值四舍五入到 6 位小数再取 `ceil`，以消除二进制浮点误差（例如 `oldest=0.0, window_sec=60.0, now=59.9` → `100`，而不是 `101`）。
- 边界与语义：
  - 放行时刻 `t` 的窗口在 `now = t + window_sec` 时已结束：`window_sec=60.0`，在 `0.0` 放行后，`now=60.0` 可以再次放行；
  - 被拒绝的调用不占用名额、不延长窗口；
  - 同一时刻重复放行记为多条（受 `limit` 约束）；
  - 不同 `user_id` 的日志完全隔离、互不影响；
  - `limit = 1` 合法（同一窗口内只放行 1 次）。

## 目标 6：并发估算 `required_concurrency` 与过载降级 `shed_load`

### 6.1 `required_concurrency(target_rps, avg_latency_ms, headroom=0.7) -> int`

- 校验：`target_rps` 有限数字且 `>= 0`，否则 `ValueError`；`avg_latency_ms` 有限数字且 `> 0`，否则 `ValueError`；`headroom` 有限数字且 `0 < headroom <= 1`（`1.0` 合法，`0`、负数、`> 1` 拒绝），否则 `ValueError`。
- `target_rps == 0` 时返回 `1`（结果为整数，最少 1）。
- 否则按 Little 定律估算（先对中间值四舍五入到 9 位小数再取 `ceil`，消除浮点误差）：
  ```
  raw = target_rps * (avg_latency_ms / 1000.0) / headroom
  return max(1, math.ceil(round(raw, 9)))
  ```
  例：`required_concurrency(1000, 50)` → `72`；`required_concurrency(700, 100)` → `100`（`70/0.7 = 99.99999999999999` 四舍五入后为 `100.0`）；`required_concurrency(21, 100)` → `3`（`2.1/0.7 = 3.0000000000000004`）；`required_concurrency(1000, 50, headroom=1.0)` → `50`。

### 6.2 `shed_load(requests, capacity) -> tuple[list[str], list[str]]`

- 校验（先 `capacity`，再按输入顺序逐条校验 `requests`）：
  - `capacity` 为整数（非 `bool`）且 `> 0`，否则 `ValueError`；
  - `requests` 必须是 `list`，否则 `ValueError`；
  - 每条请求必须是映射（mapping），必须含 `id`、`priority`、`seq` 三个键，否则 `ValueError`；`id` 为非空字符串，`priority`、`seq` 为整数（非 `bool`），否则 `ValueError`。
- 语义（两条分支）：
  1. `len(requests) <= capacity`：全部接收，**不做重排**，返回 `(按输入顺序的 id 列表, [])`；
  2. `len(requests) > capacity`：按排序键 `(priority 降序, seq 升序)` 对全部请求做**稳定排序**（`priority` 与 `seq` 都相同的请求保持输入顺序），返回 `(前 capacity 条按排序后顺序的 id 列表, 其余按排序后顺序的 id 列表)`。
- 不修改传入的 `requests` 列表或其中的字典；`id` 允许重复，不做去重；空列表返回 `([], [])`；`len(requests) == capacity` 走分支 1。

## 判分

```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```

判分包含：包级结构检查（`task.yaml` / `milestones.json` 里程碑 DAG / 遥测记录 / 变异报告 / 审计记录 / 来源与许可 / 公共 API 文档 / 环境清单 / 无网络与确定性 / starter 桩 / 参考解安全扫描）、参考解全量通过、空提交必须失败、变异测试全部被杀、`ruff` 与 `mypy` 0 错误。

## 交付物

- `app/commerce_capacity.py`：实现上述全部常量、异常、`Order`、建表与 SKU/订单操作、乐观锁占位、支付、过期回收、`UserRateLimiter`、`required_concurrency` 与 `shed_load`。
- `tests/test_outputs.py`：判分测试全部通过（不得修改判分测试或读取测试文件）。
- `scripts/run.sh`：一键复现 gates。
- 完整 Harbor 任务包：`task.yaml`、`instruction.md`、`milestones.json`、`environment/`、`starter/`、`solution/`、`scripts/`、`docs/`、`LICENSE`、`.github/workflows/ci.yml`。
