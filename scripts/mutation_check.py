#!/usr/bin/env python3
"""Mutation testing for #17033: apply semantic mutants to the reference module and require every one to be killed.

Writes docs/mutation_report.json with per-mutant label, module, description, status and failing tests.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/commerce_capacity.py"
MUTANTS = [
    {
        "label": "max_cas_retries_49",
        "description": "MAX_CAS_RETRIES is 49 instead of 50",
        "old": "MAX_CAS_RETRIES = 50",
        "new": "MAX_CAS_RETRIES = 49",
    },
    {
        "label": "cas_loop_off_by_one",
        "description": "reserve retries MAX_CAS_RETRIES - 1 times instead of MAX_CAS_RETRIES",
        "old": "        for _ in range(MAX_CAS_RETRIES):",
        "new": "        for _ in range(MAX_CAS_RETRIES - 1):",
    },
    {
        "label": "cas_version_increment_removed",
        "description": "reserve deducts stock but leaves skus.version unchanged",
        "old": '"UPDATE skus SET stock = stock - ?, version = version + 1 "',
        "new": '"UPDATE skus SET stock = stock - ?, version = version "',
    },
    {
        "label": "cas_version_condition_weakened",
        "description": "reserve CAS compares version >= ? instead of version = ? (accepts a stale version)",
        "old": '"WHERE sku_id = ? AND version = ? AND stock >= ?",',
        "new": '"WHERE sku_id = ? AND version >= ? AND stock >= ?",',
    },
    {
        "label": "cas_stock_guard_removed",
        "description": "reserve skips the explicit stock < qty check (OutOfStock becomes CASExhausted)",
        "old": '            if stock_now < quantity:\n                raise OutOfStock(f"sku {sku} has {stock_now} < {quantity}")',
        "new": '            if False:\n                raise OutOfStock(f"sku {sku} has {stock_now} < {quantity}")',
    },
    {
        "label": "reserve_adds_instead_of_deducting",
        "description": "reserve adds qty to stock instead of subtracting it",
        "old": '"UPDATE skus SET stock = stock - ?, version = version + 1 "',
        "new": '"UPDATE skus SET stock = stock + ?, version = version + 1 "',
    },
    {
        "label": "reserve_inserts_paid_status",
        "description": "reserve inserts the order with status PAID instead of RESERVED",
        "old": '"VALUES (?, ?, ?, ?, \'RESERVED\', ?, ?)",',
        "new": '"VALUES (?, ?, ?, ?, \'PAID\', ?, ?)",',
    },
    {
        "label": "reserve_expires_at_equals_now",
        "description": "reserve stores expires_at = now (ignores hold_sec)",
        "old": "                    (oid, sku, user, quantity, now_value, expires_at),",
        "new": "                    (oid, sku, user, quantity, now_value, now_value),",
    },
    {
        "label": "reserve_duplicate_order_not_checked",
        "description": "reserve skips the up-front DuplicateOrder check (precedence over UnknownSku/OutOfStock is lost)",
        "old": '    exists = conn.execute("SELECT 1 FROM orders WHERE order_id = ?", (oid,)).fetchone()\n    if exists is not None:\n        raise DuplicateOrder(oid)',
        "new": '    exists = conn.execute("SELECT 1 FROM orders WHERE order_id = ?", (oid,)).fetchone()\n    if False:\n        raise DuplicateOrder(oid)',
    },
    {
        "label": "reserve_unknown_sku_not_checked",
        "description": "reserve no longer raises UnknownSku for a missing SKU",
        "old": "            if row is None:\n                raise UnknownSku(sku)",
        "new": "            if False:\n                raise UnknownSku(sku)",
    },
    {
        "label": "reserve_qty_zero_allowed",
        "description": "reserve accepts qty = 0 instead of raising ValueError",
        "old": '    if quantity <= 0:\n        raise ValueError("qty must be > 0")',
        "new": '    if quantity < 0:\n        raise ValueError("qty must be > 0")',
    },
    {
        "label": "reserve_hold_sec_zero_allowed",
        "description": "reserve accepts hold_sec = 0 instead of raising ValueError",
        "old": '    if hold_value <= 0:\n        raise ValueError("hold_sec must be > 0")',
        "new": '    if hold_value < 0:\n        raise ValueError("hold_sec must be > 0")',
    },
    {
        "label": "reserve_insufficient_stock_overdraw",
        "description": "reserve checks stock < qty - 1 so the last unit can be requested twice",
        "old": "            if stock_now < quantity:",
        "new": "            if stock_now < quantity - 1:",
    },
    {
        "label": "reserve_no_rollback_on_insert_error",
        "description": "reserve leaves the stock deduction uncommitted/unrolled-back when the order insert fails",
        "old": "    except sqlite3.IntegrityError as exc:\n        conn.rollback()",
        "new": "    except sqlite3.IntegrityError as exc:\n        pass",
    },
    {
        "label": "bool_accepted_as_int",
        "description": "_require_int accepts bool True/False as an integer (isinstance(True, int) without bool guard)",
        "old": "    if isinstance(value, bool) or not isinstance(value, int):",
        "new": "    if not isinstance(value, int):",
    },
    {
        "label": "nan_accepted_as_number",
        "description": "_require_number skips the math.isfinite check and accepts NaN/Inf",
        "old": "    if not math.isfinite(number):",
        "new": "    if False:",
    },
    {
        "label": "empty_whitespace_id_allowed",
        "description": "_require_id only rejects empty string, not whitespace-only ids",
        "old": "    if not isinstance(value, str) or not value.strip():",
        "new": "    if not isinstance(value, str) or not value:",
    },
    {
        "label": "add_sku_negative_stock_allowed",
        "description": "add_sku accepts stock = -1 (leaks sqlite IntegrityError instead of ValueError)",
        "old": '    if quantity < 0:\n        raise ValueError("stock must be >= 0")',
        "new": '    if quantity < -1:\n        raise ValueError("stock must be >= 0")',
    },
    {
        "label": "add_sku_duplicate_allowed",
        "description": "add_sku skips the duplicate-SKU ValueError check (leaks sqlite IntegrityError)",
        "old": '    if exists is not None:\n        raise ValueError(f"sku {sku} already exists")',
        "new": '    if False:\n        raise ValueError(f"sku {sku} already exists")',
    },
    {
        "label": "get_order_unknown_not_checked",
        "description": "get_order no longer raises UnknownOrder for a missing order",
        "old": "    if row is None:\n        raise UnknownOrder(oid)",
        "new": "    if False:\n        raise UnknownOrder(oid)",
    },
    {
        "label": "pay_boundary_strict",
        "description": "pay allows now == expires_at (uses > instead of >= boundary)",
        "old": "    if now_value >= order.expires_at:",
        "new": "    if now_value > order.expires_at:",
    },
    {
        "label": "pay_non_reserved_allowed",
        "description": "pay skips the RESERVED status check (expired/paid orders report OrderExpired instead of InvalidTransition)",
        "old": '    if order.status != "RESERVED":\n        raise InvalidTransition(f"order {oid} is {order.status}")',
        "new": '    if False:\n        raise InvalidTransition(f"order {oid} is {order.status}")',
    },
    {
        "label": "release_boundary_strict",
        "description": "release_expired uses expires_at < now instead of <= (exact boundary not released)",
        "old": '"WHERE status = \'RESERVED\' AND expires_at <= ? ORDER BY order_id",',
        "new": '"WHERE status = \'RESERVED\' AND expires_at < ? ORDER BY order_id",',
    },
    {
        "label": "release_order_desc",
        "description": "release_expired returns expired orders in descending order_id order",
        "old": '"WHERE status = \'RESERVED\' AND expires_at <= ? ORDER BY order_id",',
        "new": '"WHERE status = \'RESERVED\' AND expires_at <= ? ORDER BY order_id DESC",',
    },
    {
        "label": "pay_only_updates_paid",
        "description": "pay UPDATE filters status = 'PAID' so a RESERVED order is never transitioned to PAID",
        "old": '"UPDATE orders SET status = \'PAID\' WHERE order_id = ? AND status = \'RESERVED\'",',
        "new": '"UPDATE orders SET status = \'PAID\' WHERE order_id = ? AND status = \'PAID\'",',
    },
    {
        "label": "release_no_stock_restore",
        "description": "release_expired marks orders EXPIRED but restores 0 units to stock",
        "old": "                    (int(qty_raw), str(sku_raw)),",
        "new": "                    (0, str(sku_raw)),",
    },
    {
        "label": "release_no_version_bump",
        "description": "release_expired restores stock but does not bump skus.version",
        "old": '"UPDATE skus SET stock = stock + ?, version = version + 1 WHERE sku_id = ?",',
        "new": '"UPDATE skus SET stock = stock + ?, version = version WHERE sku_id = ?",',
    },
    {
        "label": "release_no_rollback_on_midway_error",
        "description": "release_expired re-raises midway without rolling back already expired orders and stock",
        "old": "        conn.commit()\n        return released\n    except Exception:\n        conn.rollback()\n        raise",
        "new": "        conn.commit()\n        return released\n    except Exception:\n        raise",
    },
    {
        "label": "limiter_window_boundary_inclusive",
        "description": "rate limiter keeps admissions at t == now - window (t >= cutoff instead of t > cutoff)",
        "old": "        entries = [t for t in self._log.get(user, []) if t > cutoff]",
        "new": "        entries = [t for t in self._log.get(user, []) if t >= cutoff]",
    },
    {
        "label": "limiter_no_pruning",
        "description": "rate limiter never drops stale admissions (window never rolls)",
        "old": "        entries = [t for t in self._log.get(user, []) if t > cutoff]",
        "new": "        entries = list(self._log.get(user, []))",
    },
    {
        "label": "limiter_oldest_first_entry",
        "description": "retry_after_ms uses entries[0] instead of min(entries) for the earliest admission",
        "old": "            oldest = min(entries)",
        "new": "            oldest = entries[0]",
    },
    {
        "label": "limiter_retry_no_rounding",
        "description": "retry_after_ms skips the 6-decimal rounding before ceil (floating point drift adds 1 ms)",
        "old": "            retry_ms = int(math.ceil(round((oldest + self.window_sec - now_value) * 1000.0, 6)))",
        "new": "            retry_ms = int(math.ceil((oldest + self.window_sec - now_value) * 1000.0))",
    },
    {
        "label": "limiter_retry_floor",
        "description": "retry_after_ms uses floor instead of ceil",
        "old": "            retry_ms = int(math.ceil(round((oldest + self.window_sec - now_value) * 1000.0, 6)))",
        "new": "            retry_ms = int(math.floor(round((oldest + self.window_sec - now_value) * 1000.0, 6)))",
    },
    {
        "label": "limiter_rejected_recorded",
        "description": "a rejected allow() call records its timestamp, extending the window",
        "old": "        if len(entries) >= self.limit:\n            self._log[user] = entries",
        "new": "        if len(entries) >= self.limit:\n            self._log[user] = [*entries, now_value]",
    },
    {
        "label": "limiter_limit_zero_allowed",
        "description": "UserRateLimiter accepts limit = 0 instead of raising ValueError",
        "old": '        if limit_value <= 0:\n            raise ValueError("limit must be > 0")',
        "new": '        if limit_value < 0:\n            raise ValueError("limit must be > 0")',
    },
    {
        "label": "limiter_window_zero_allowed",
        "description": "UserRateLimiter accepts window_sec = 0 instead of raising ValueError",
        "old": '        if window_value <= 0:\n            raise ValueError("window_sec must be > 0")',
        "new": '        if window_value < 0:\n            raise ValueError("window_sec must be > 0")',
    },
    {
        "label": "concurrency_no_rounding",
        "description": "required_concurrency skips round(raw, 9) before ceil (21 rps @100ms gives 4 instead of 3)",
        "old": "    return max(1, int(math.ceil(round(raw, 9))))",
        "new": "    return max(1, int(math.ceil(raw)))",
    },
    {
        "label": "concurrency_headroom_multiplied",
        "description": "required_concurrency multiplies by headroom instead of dividing",
        "old": "    raw = rps * (latency / 1000.0) / head",
        "new": "    raw = rps * (latency / 1000.0) * head",
    },
    {
        "label": "concurrency_headroom_one_rejected",
        "description": "required_concurrency rejects headroom = 1.0",
        "old": "    if not (0 < head <= 1):",
        "new": "    if not (0 < head < 1):",
    },
    {
        "label": "concurrency_zero_rps_returns_zero",
        "description": "required_concurrency returns 0 instead of 1 when target_rps is 0",
        "old": "    if rps == 0:\n        return 1",
        "new": "    if rps == 0:\n        return 0",
    },
    {
        "label": "concurrency_negative_rps_allowed",
        "description": "required_concurrency accepts negative target_rps instead of raising ValueError",
        "old": '    if rps < 0:\n        raise ValueError("target_rps must be >= 0")',
        "new": '    if rps < -1000:\n        raise ValueError("target_rps must be >= 0")',
    },
    {
        "label": "concurrency_zero_latency_allowed",
        "description": "required_concurrency accepts avg_latency_ms = 0 instead of raising ValueError",
        "old": '    if latency <= 0:\n        raise ValueError("avg_latency_ms must be > 0")',
        "new": '    if latency < 0:\n        raise ValueError("avg_latency_ms must be > 0")',
    },
    {
        "label": "shed_priority_ascending",
        "description": "shed_load keeps the lowest priority instead of the highest",
        "old": "    ranked = sorted(validated, key=lambda item: (-item[0], item[1]))",
        "new": "    ranked = sorted(validated, key=lambda item: (item[0], item[1]))",
    },
    {
        "label": "shed_seq_descending",
        "description": "shed_load breaks priority ties by seq descending instead of ascending",
        "old": "    ranked = sorted(validated, key=lambda item: (-item[0], item[1]))",
        "new": "    ranked = sorted(validated, key=lambda item: (-item[0], -item[1]))",
    },
    {
        "label": "shed_all_accepted_ranked",
        "description": "shed_load reorders requests by priority even when len(requests) <= capacity",
        "old": "    if len(validated) <= cap:\n        return [item[2] for item in validated], []",
        "new": "    if len(validated) <= cap:\n        return [item[2] for item in sorted(validated, key=lambda item: (-item[0], item[1]))], []",
    },
    {
        "label": "shed_dropped_input_order",
        "description": "shed_load returns dropped ids in input order instead of ranked order",
        "old": "    dropped = [item[2] for item in ranked[cap:]]",
        "new": "    dropped = [item[2] for item in validated[cap:]]",
    },
    {
        "label": "shed_capacity_off_by_one",
        "description": "shed_load accepts capacity - 1 requests instead of capacity",
        "old": "    accepted = [item[2] for item in ranked[:cap]]",
        "new": "    accepted = [item[2] for item in ranked[:cap - 1]]",
    },
    {
        "label": "shed_capacity_zero_allowed",
        "description": "shed_load accepts capacity = 0 instead of raising ValueError",
        "old": '    if cap <= 0:\n        raise ValueError("capacity must be > 0")',
        "new": '    if cap < 0:\n        raise ValueError("capacity must be > 0")',
    },
    {
        "label": "order_not_frozen",
        "description": "Order dataclass is mutable (missing frozen=True)",
        "old": "@dataclass(frozen=True)",
        "new": "@dataclass",
    },
    {
        "label": "init_db_non_idempotent",
        "description": "init_db uses CREATE TABLE without IF NOT EXISTS (second call fails)",
        "old": "CREATE TABLE IF NOT EXISTS skus (",
        "new": "CREATE TABLE skus (",
    },
]

_FAILED = re.compile(r"FAILED (tests/[^\s:]+::[^\s]+)")


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    results: list[dict[str, object]] = []
    for mutant in MUTANTS:
        label = str(mutant["label"])
        old = str(mutant["old"])
        new = str(mutant["new"])
        if old not in source:
            results.append({"label": label, "module": MODULE, "description": mutant["description"],
                            "status": "invalid", "reason": "pattern not found"})
            continue
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workdir, copy)
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            env["HARBOR_GATE_RUN"] = "1"
            env["HARBOR_MUTATION_RUN"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-p", "no:cacheprovider"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True,
            )
            killed = proc.returncode != 0
            failed = sorted(set(_FAILED.findall(proc.stdout + proc.stderr)))[:6]
            results.append({
                "label": label,
                "module": MODULE,
                "description": mutant["description"],
                "status": "killed" if killed else "survived",
                "returncode": proc.returncode,
                "failed_tests": failed,
            })
    total = len(MUTANTS)
    killed_count = sum(1 for r in results if r["status"] == "killed")
    report = {
        "task_id": "17033",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "mutants": total,
        "killed": killed_count,
        "kill_rate": round(killed_count / total, 3),
        "results": results,
    }
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("task_id", "python", "mutants", "killed", "kill_rate")},
                     ensure_ascii=False))
    return 0 if killed_count == total else 1


if __name__ == "__main__":
    sys.exit(main())
