# 模型试做记录 · #17033

- **目的**：交付前验证 `instruction.md` 足以让模型从零实现任务并通过判分（AC5）。
- **试做模型**：`claude`（任务作者同系列模型；在隔离目录 `.trial-17033/` 中仅依据 `instruction.md` 与 `starter/` 桩重新实现，不参考 `solution/` 代码）。
- **试做时间**：2026-12-28T07:50:00Z（UTC）。
- **环境**：Python 3.12.16 · sqlite3 3.46.1 · 无网络（pytest 夹具禁用 socket）。
- **输入**：`instruction.md`（11,385 字符）+ `starter/app/*`（192 字符）；估算 `tokens_in = ceil(chars/4) = 2895`。
- **产出**：`.trial-17033/app/commerce_capacity.py`（303 行，9,963 字符）；估算 `tokens_out = ceil(chars/4) = 2491`。
- **判分（全量）**：`HARBOR_WORKDIR=.trial-17033 python3 -m pytest tests/test_outputs.py` → **46 passed**（exit 0；见 `docs/audit_record.json` 的 `model_trial.duration_sec`）。
- **结论**：`instruction.md` 中的 2 个常量、7 个异常（含基类）、`Order` frozen dataclass 7 字段顺序、2 张表 10 列与索引/`CHECK`、8 个函数签名与默认值、`UserRateLimiter` 构造与 `allow`、输入校验三类规则与校验顺序、CAS 循环 SQL 与 50 次边界、`pay`/`release_expired` 的等号边界与状态优先级、`retry_after_ms` 的 `max(1, ceil(round(ms, 6)))` 与 `min(entries)`、`required_concurrency` 的 `round(raw, 9)`、`shed_load` 两条分支与稳定排序足以复现全部判分行为；无需查看参考解。
- **对抗性 QA 暴露的题面缺口（已在试做前修复）**：初版题面仅 3,385 字符的 6 条概述，未列公共符号、异常基类、DDL 与列序、校验规则、判定顺序、边界与浮点口径 —— 见 `docs/PROVENANCE.md`。
- **局限**：不是第三方盲测模型；tokens 为字符数估算（未接真实分词器）。
