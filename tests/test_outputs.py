"""Grading tests for Harbor task #17033 (电商交易 · 性能与容量工程)."""
from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import json
import os
import socket
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

cc: Any = importlib.import_module("app.commerce_capacity")

REQUIRED_FILES = (
    "task.yaml", "instruction.md", "milestones.json", "README.md", "pyproject.toml", "LICENSE",
    "starter/app/__init__.py", "starter/app/commerce_capacity.py",
    "solution/solve.sh", "solution/app/__init__.py", "solution/app/commerce_capacity.py",
    "tests/test_outputs.py", "scripts/run.sh", "scripts/validate_structure.py",
    "scripts/mutation_check.py", "scripts/run_milestones.py",
    "environment/README.md", "environment/requirements-dev.txt", "environment/check_env.py",
    "docs/SOURCES.md", "docs/PROVENANCE.md", "docs/audit_record.json", "docs/mutation_report.json",
    "docs/run-telemetry.jsonl", "docs/test-results.txt", "docs/dag.md",
    "docs/model-trial.md", "docs/anti-cheat-audit.md",
    ".github/workflows/ci.yml", ".gitignore",
)
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
PUBLIC_SYMBOLS = (
    "MAX_CAS_RETRIES", "DEFAULT_HOLD_SEC",
    "Order", "UnknownSku", "UnknownOrder", "OutOfStock", "DuplicateOrder", "InvalidTransition",
    "OrderExpired", "CASExhausted", "UserRateLimiter",
    "init_db", "add_sku", "get_order", "reserve", "pay", "release_expired",
    "required_concurrency", "shed_load", "allow",
    "skus", "orders", "sku_id", "stock", "version", "order_id", "user_id", "qty", "status",
    "created_at", "expires_at", "idx_orders_status",
    "RESERVED", "PAID", "EXPIRED",
    "KeyError", "ValueError", "RuntimeError", "FrozenInstanceError",
    "MAX_CAS_RETRIES = 50", "DEFAULT_HOLD_SEC = 300.0",
    "headroom: float = 0.7", "hold_sec: float = DEFAULT_HOLD_SEC",
    "CHECK(stock >= 0)", "math.isfinite", "retry_after_ms",
)
FORBIDDEN_IMPORTS = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib"}
NON_DETERMINISTIC_IMPORTS = {"time", "datetime", "random", "secrets", "uuid"}
FIXTURE_LITERALS = (
    "sku1", "sku2", "sku3", "sku_a", "sku_b", "sku_neg", "sku_x",
    "o1", "o2", "o3", "o4", "o5", "o6", "o_bad", "o_missing", "o-10", "o-2", "o-3",
    "u1", "u2", "u3", "u_bad",
    "req-2", "req-5", "req-8", "req-1", "first", "second", "third",
    "n1", "n2", "n3", "dup",
)
GATE_RUN = os.environ.get("HARBOR_GATE_RUN") == "1"
BOOTSTRAP = os.environ.get("HARBOR_TELEMETRY_BOOTSTRAP") == "1"
MUTATION_RUN = os.environ.get("HARBOR_MUTATION_RUN") == "1"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("network is disabled for this Harbor task")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _fresh(stock: int = 10) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    cc.init_db(conn)
    cc.add_sku(conn, "sku1", stock)
    return conn


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def _sku_row(conn: sqlite3.Connection, sku_id: str = "sku1") -> tuple[int, int]:
    row = conn.execute("SELECT stock, version FROM skus WHERE sku_id = ?", (sku_id,)).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


class _ZeroRowCursor:
    rowcount = 0

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[Any]:
        return []


class _FlakyConnection:
    """Proxy connection: the first `failures` CAS UPDATEs report rowcount 0 (stale version)."""

    def __init__(self, inner: sqlite3.Connection, failures: int) -> None:
        self._inner = inner
        self._remaining = failures
        self.update_attempts = 0

    def execute(self, sql: str, params: Any = ()) -> Any:
        if sql.startswith("UPDATE skus SET stock = stock - ?"):
            self.update_attempts += 1
            if self._remaining > 0:
                self._remaining -= 1
                return _ZeroRowCursor()
        return self._inner.execute(sql, params)

    def commit(self) -> None:
        self._inner.commit()

    def rollback(self) -> None:
        self._inner.rollback()


# -- package-level checks (AC1 / AC3 / AC4 / AC5 / AC6) ----------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "17033"
    assert meta["grading"]["reference_must_pass"] is True
    assert meta["grading"]["empty_must_fail"] is True
    assert meta["grading"]["min_kill_rate"] == 1.0
    for rel in REQUIRED_FILES:
        if (GATE_RUN or BOOTSTRAP) and rel in ("docs/test-results.txt", "docs/mutation_report.json",
                                               "docs/run-telemetry.jsonl"):
            continue
        assert (TASK_ROOT / rel).exists(), rel
    assert (os.stat(TASK_ROOT / "scripts" / "run.sh").st_mode & 0o777) == 0o755
    assert os.access(TASK_ROOT / "solution" / "solve.sh", os.X_OK)
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 300
    assert (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8").strip()


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5
    assert {"M1", "M6"} <= set(nodes)
    assert ms["task_id"] == "17033"
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    derived_edges = {(dep, k) for k, v in nodes.items() for dep in v["depends_on"]}
    explicit_edges = {(e["from"], e["to"]) for e in ms["edges"]}
    assert explicit_edges == derived_edges, "edges must match depends_on"
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    fields = " ".join(ms["telemetry"]["fields"]).lower()
    for need in ("milestone_id", "timestamp", "started_at", "finished_at", "wait_ms", "token"):
        assert need in fields, need
    assert ms["telemetry"]["log_path"] == "docs/run-telemetry.jsonl"


def test_telemetry_records() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    telemetry_path = TASK_ROOT / "docs" / "run-telemetry.jsonl"
    if (GATE_RUN or BOOTSTRAP) and not telemetry_path.exists():
        return
    lines = [json.loads(line) for line in telemetry_path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    ids = {m["id"] for m in ms["milestones"]}
    if not GATE_RUN and not BOOTSTRAP:
        assert len(lines) == len(ids)
        assert {row["milestone_id"] for row in lines} == ids
    for row in lines:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        for field in ("tokens_in", "tokens_out", "agent_turns"):
            assert isinstance(row[field], int) and row[field] >= 0
        assert isinstance(row["wait_ms"], int) and row["wait_ms"] >= 0
        assert datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
        assert isinstance(row.get("exit_code"), int)


def test_mutation_report() -> None:
    if MUTATION_RUN:
        # Inside a mutation subprocess the on-disk report describes the previous run; the mutant
        # must be killed by behavioural tests, never by a stale report.
        return
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["task_id"] == "17033"
    assert report["mutants"] >= 18
    assert report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert all(r["status"] == "killed" for r in report["results"])
    assert len({r["label"] for r in report["results"]}) == report["mutants"]
    assert all(r.get("description") and r.get("module") for r in report["results"])
    assert all(r.get("failed_tests") for r in report["results"])
    assert report.get("python", "").startswith("3.12")


def test_audit_record_schema() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "17033"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["result"] == "passed"
    assert trial["run_at"]
    assert trial["duration_sec"] > 0
    assert trial["tokens_in"] > 0 and trial["tokens_out"] > 0
    assert "passed" in trial["pytest"]
    assert trial.get("notes")
    anti = audit["anti_cheat"]
    assert anti["status"] == "passed"
    assert len(anti["checks"]) >= 5
    assert all(c["result"] == "pass" and c["method"] and c["evidence"] for c in anti["checks"])


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw
    for stale in ("患者", "租户"):
        assert stale not in text, stale
    lic = (TASK_ROOT / "LICENSE").read_text(encoding="utf-8")
    for kw in ("AI", "training", "evaluation", "modify", "redistribute"):
        assert kw.lower() in lic.lower(), kw
    prov = (TASK_ROOT / "docs" / "PROVENANCE.md").read_text(encoding="utf-8")
    assert "17033" in prov and "原创" in prov
    for item in ("| 1 |", "| 2 |", "| 3 |", "| 4 |", "| 5 |", "| 6 |", "| 7 |", "| 8 |"):
        assert item in prov, item


def test_instruction_documents_public_api() -> None:
    text = (TASK_ROOT / "instruction.md").read_text(encoding="utf-8")
    for sym in PUBLIC_SYMBOLS:
        assert sym in text, sym
    for phrase in ("Python 3.12", "HARBOR_WORKDIR", "SQLite", "sqlite3", "参数化", "幂等",
                   "frozen=True", "无网络", "稳定排序", "回滚"):
        assert phrase in text, phrase


def test_environment_manifest() -> None:
    readme = (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8")
    req = (TASK_ROOT / "environment" / "requirements-dev.txt").read_text(encoding="utf-8")
    for kw in ("3.12", "无网络", "no network"):
        assert kw in readme, kw
    for pkg in ("pytest", "ruff", "mypy", "PyYAML"):
        assert pkg.lower() in req.lower(), pkg
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "3.12" in ci and "run_milestones.py" in ci


def test_no_network_dependencies() -> None:
    modules = [p for p in (WORKDIR / "app").glob("*.py") if p.name != "__init__.py"]
    assert len(modules) >= 1
    for mod in modules:
        imports = _imports(mod)
        assert not imports & FORBIDDEN_IMPORTS, mod.name
        assert not imports & NON_DETERMINISTIC_IMPORTS, mod.name
        text = mod.read_text(encoding="utf-8")
        assert "tests" not in text, mod.name
        assert "HARBOR_WORKDIR" not in text, mod.name


def test_starter_is_stub() -> None:
    stub = (TASK_ROOT / "starter" / "app" / "commerce_capacity.py").read_text(encoding="utf-8")
    assert "NotImplementedError" in stub and len(stub) < 300
    for sym in ("def init_db", "def reserve", "def pay", "class Order", "class UnknownSku"):
        assert sym not in stub


def test_test_results_artifact() -> None:
    if GATE_RUN or BOOTSTRAP:
        return
    text = (TASK_ROOT / "docs" / "test-results.txt").read_text(encoding="utf-8")
    assert "ALL GATES PASSED" in text
    assert "passed" in text
    assert "/workspace" not in text and "bounty-work" not in text
    assert "FAIL:" not in text


def test_reference_module_safety() -> None:
    path = TASK_ROOT / "solution" / "app" / "commerce_capacity.py"
    text = path.read_text(encoding="utf-8")
    for literal in FIXTURE_LITERALS:
        assert literal not in text, literal
    for marker in ("ghp_", "github_pat_", "AKIA", "-----BEGIN", "PRIVATE KEY"):
        assert marker not in text, marker
    assert "isinstance(value, bool)" in text
    assert "math.isfinite" in text
    assert "conn.rollback()" in text
    assert "?" in text
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute" and node.args
                and isinstance(node.args[0], ast.JoinedStr)):
            raise AssertionError("solution interpolates an f-string into SQL")


# -- constants, exceptions, dataclass, signatures ----------------------------
def test_public_constants_exceptions_and_order_dataclass() -> None:
    assert cc.MAX_CAS_RETRIES == 50
    assert cc.DEFAULT_HOLD_SEC == 300.0
    assert issubclass(cc.UnknownSku, KeyError)
    assert issubclass(cc.UnknownOrder, KeyError)
    for exc in (cc.OutOfStock, cc.DuplicateOrder, cc.InvalidTransition, cc.OrderExpired):
        assert issubclass(exc, ValueError)
    assert issubclass(cc.CASExhausted, RuntimeError)
    fields = [f.name for f in dataclasses.fields(cc.Order)]
    assert fields == ["order_id", "sku_id", "user_id", "qty", "status", "created_at", "expires_at"]
    order = cc.Order("o1", "sku1", "u1", 2, "RESERVED", 1.0, 2.0)
    assert (order.order_id, order.sku_id, order.user_id, order.qty, order.status,
            order.created_at, order.expires_at) == ("o1", "sku1", "u1", 2, "RESERVED", 1.0, 2.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        order.status = "PAID"
    assert cc.Order("o1", "sku1", "u1", 2, "RESERVED", 1.0, 2.0) == order
    reserve_sig = inspect.signature(cc.reserve)
    assert list(reserve_sig.parameters) == ["conn", "order_id", "sku_id", "user_id", "qty", "now", "hold_sec"]
    assert reserve_sig.parameters["hold_sec"].default == 300.0
    assert list(inspect.signature(cc.pay).parameters) == ["conn", "order_id", "now"]
    assert list(inspect.signature(cc.release_expired).parameters) == ["conn", "now"]
    shed_sig = inspect.signature(cc.shed_load)
    assert list(shed_sig.parameters) == ["requests", "capacity"]
    rc_sig = inspect.signature(cc.required_concurrency)
    assert list(rc_sig.parameters) == ["target_rps", "avg_latency_ms", "headroom"]
    assert rc_sig.parameters["headroom"].default == 0.7
    limiter_sig = inspect.signature(cc.UserRateLimiter.__init__)
    assert list(limiter_sig.parameters) == ["self", "limit", "window_sec"]


# -- schema ------------------------------------------------------------------
def test_init_db_schema_columns_and_index() -> None:
    conn = sqlite3.connect(":memory:")
    cc.init_db(conn)
    sku_cols = [(r[1], r[2].upper(), r[3], r[4], r[5]) for r in conn.execute("PRAGMA table_info(skus)")]
    assert sku_cols == [
        ("sku_id", "TEXT", 0, None, 1),
        ("stock", "INTEGER", 1, None, 0),
        ("version", "INTEGER", 1, "0", 0),
    ]
    order_cols = [(r[1], r[2].upper(), r[3], r[4], r[5]) for r in conn.execute("PRAGMA table_info(orders)")]
    assert order_cols == [
        ("order_id", "TEXT", 0, None, 1),
        ("sku_id", "TEXT", 1, None, 0),
        ("user_id", "TEXT", 1, None, 0),
        ("qty", "INTEGER", 1, None, 0),
        ("status", "TEXT", 1, None, 0),
        ("created_at", "REAL", 1, None, 0),
        ("expires_at", "REAL", 1, None, 0),
    ]
    indexes = {r[1] for r in conn.execute("PRAGMA index_list(orders)")}
    assert "idx_orders_status" in indexes
    index_cols = [r[2] for r in conn.execute("PRAGMA index_info(idx_orders_status)")]
    assert index_cols == ["status"]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO skus (sku_id, stock, version) VALUES ('sku_x', -1, 0)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO skus (sku_id, stock) VALUES ('sku_x', NULL)")


def test_init_db_idempotent_preserves_data() -> None:
    conn = _fresh(7)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 10.0)
    cc.init_db(conn)
    cc.init_db(conn)
    assert _sku_row(conn) == (5, 1)
    assert cc.get_order(conn, "o1").status == "RESERVED"
    cc.add_sku(conn, "sku2", 1)
    assert _sku_row(conn, "sku2") == (1, 0)


# -- add_sku -----------------------------------------------------------------
def test_add_sku_validation_and_duplicate() -> None:
    conn = sqlite3.connect(":memory:")
    cc.init_db(conn)
    cc.add_sku(conn, "sku1", 0)
    assert _sku_row(conn) == (0, 0)
    with pytest.raises(ValueError):
        cc.add_sku(conn, "sku1", 5)
    for bad_stock in (-1, True, False, 1.5, "5", None):
        with pytest.raises(ValueError):
            cc.add_sku(conn, "sku2", bad_stock)
    for bad_id in ("", "   ", None, 5):
        with pytest.raises(ValueError):
            cc.add_sku(conn, bad_id, 1)
    assert conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0] == 1


# -- reserve -----------------------------------------------------------------
def test_reserve_deducts_stock_versions_and_returns_order() -> None:
    conn = _fresh(5)
    first = cc.reserve(conn, "o1", "sku1", "u1", 3, 10.0, hold_sec=60)
    assert first == cc.Order("o1", "sku1", "u1", 3, "RESERVED", 10.0, 70.0)
    assert _sku_row(conn) == (2, 1)
    assert cc.get_order(conn, "o1") == first
    second = cc.reserve(conn, "o2", "sku1", "u2", 2, 11.0)
    assert second.status == "RESERVED"
    assert second.expires_at == 311.0
    assert second.created_at == 11.0
    assert _sku_row(conn) == (0, 2)
    row = conn.execute(
        "SELECT sku_id, user_id, qty, status, created_at, expires_at FROM orders WHERE order_id = 'o2'"
    ).fetchone()
    assert row == ("sku1", "u2", 2, "RESERVED", 11.0, 311.0)


def test_reserve_exact_stock_boundary_and_out_of_stock() -> None:
    conn = _fresh(5)
    order = cc.reserve(conn, "o1", "sku1", "u1", 5, 10.0)
    assert order.status == "RESERVED"
    assert _sku_row(conn) == (0, 1)
    with pytest.raises(cc.OutOfStock):
        cc.reserve(conn, "o2", "sku1", "u2", 1, 11.0)
    assert _sku_row(conn) == (0, 1)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    with pytest.raises(cc.UnknownOrder):
        cc.get_order(conn, "o2")
    cc.add_sku(conn, "sku2", 0)
    with pytest.raises(cc.OutOfStock):
        cc.reserve(conn, "o3", "sku2", "u1", 1, 12.0)
    assert _sku_row(conn, "sku2") == (0, 0)


def test_reserve_validation_types_and_edges() -> None:
    conn = _fresh(5)
    for bad_qty in (0, -1, True, False, 1.5, "1", None):
        with pytest.raises(ValueError):
            cc.reserve(conn, "o1", "sku1", "u1", bad_qty, 10.0)
    for bad_hold in (0, -5.0, float("nan"), float("inf"), float("-inf"), True, "60", None):
        with pytest.raises(ValueError):
            cc.reserve(conn, "o1", "sku1", "u1", 1, 10.0, hold_sec=bad_hold)
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "10", None):
        with pytest.raises(ValueError):
            cc.reserve(conn, "o1", "sku1", "u1", 1, bad_now)
    for bad_id in ("", "  ", None, 3):
        with pytest.raises(ValueError):
            cc.reserve(conn, bad_id, "sku1", "u1", 1, 10.0)
        with pytest.raises(ValueError):
            cc.reserve(conn, "o1", bad_id, "u1", 1, 10.0)
        with pytest.raises(ValueError):
            cc.reserve(conn, "o1", "sku1", bad_id, 1, 10.0)
    assert _sku_row(conn) == (5, 0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    order = cc.reserve(conn, "o1", "sku1", "u1", 1, 10, hold_sec=30)
    assert isinstance(order.created_at, float) and isinstance(order.expires_at, float)
    assert (order.created_at, order.expires_at) == (10.0, 40.0)


def test_reserve_unknown_sku_and_duplicate_order_precedence() -> None:
    conn = _fresh(5)
    with pytest.raises(cc.UnknownSku):
        cc.reserve(conn, "o1", "sku_missing", "u1", 1, 10.0)
    assert _sku_row(conn) == (5, 0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    cc.reserve(conn, "o1", "sku1", "u1", 1, 10.0, hold_sec=60)
    with pytest.raises(cc.DuplicateOrder):
        cc.reserve(conn, "o1", "sku1", "u2", 1, 11.0)
    with pytest.raises(cc.DuplicateOrder):
        cc.reserve(conn, "o1", "sku_missing", "u2", 1, 11.0)
    with pytest.raises(cc.DuplicateOrder):
        cc.reserve(conn, "o1", "sku1", "u2", 99, 11.0)
    with pytest.raises(ValueError) as excinfo:
        cc.reserve(conn, "o1", "sku1", "u1", 0, 10.0)
    assert not isinstance(excinfo.value, cc.DuplicateOrder)
    assert cc.release_expired(conn, 1000.0) == ["o1"]
    assert cc.get_order(conn, "o1").status == "EXPIRED"
    with pytest.raises(cc.DuplicateOrder):
        cc.reserve(conn, "o1", "sku1", "u1", 1, 1001.0)
    assert _sku_row(conn) == (5, 2)


def test_reserve_cas_retry_succeeds_after_conflicts() -> None:
    conn = _fresh(5)
    flaky = _FlakyConnection(conn, failures=2)
    order = cc.reserve(flaky, "o1", "sku1", "u1", 2, 10.0, hold_sec=10)
    assert flaky.update_attempts == 3
    assert order == cc.Order("o1", "sku1", "u1", 2, "RESERVED", 10.0, 20.0)
    assert _sku_row(conn) == (3, 1)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


def test_reserve_cas_exhausted_after_max_retries() -> None:
    conn = _fresh(5)
    flaky = _FlakyConnection(conn, failures=50)
    with pytest.raises(cc.CASExhausted):
        cc.reserve(flaky, "o1", "sku1", "u1", 2, 10.0)
    assert flaky.update_attempts == 50
    assert _sku_row(conn) == (5, 0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    lucky = _FlakyConnection(conn, failures=49)
    order = cc.reserve(lucky, "o1", "sku1", "u1", 2, 10.0)
    assert lucky.update_attempts == 50
    assert order.status == "RESERVED"
    assert _sku_row(conn) == (3, 1)


def test_reserve_cas_version_guard_retries_on_concurrent_bump(tmp_path: Path) -> None:
    db = tmp_path / "shop.db"
    setup = sqlite3.connect(str(db))
    cc.init_db(setup)
    cc.add_sku(setup, "sku1", 5)
    setup.close()
    conn = sqlite3.connect(str(db))
    other = sqlite3.connect(str(db))

    class _RacingConnection:
        def __init__(self, inner: sqlite3.Connection, racer: sqlite3.Connection) -> None:
            self._inner = inner
            self._racer = racer
            self.raced = False
            self.attempts = 0

        def execute(self, sql: str, params: Any = ()) -> Any:
            if sql.startswith("UPDATE skus SET stock = stock - ?"):
                self.attempts += 1
                if not self.raced:
                    self.raced = True
                    self._racer.execute(
                        "UPDATE skus SET version = version + 1 WHERE sku_id = ?", ("sku1",)
                    )
                    self._racer.commit()
            return self._inner.execute(sql, params)

        def commit(self) -> None:
            self._inner.commit()

        def rollback(self) -> None:
            self._inner.rollback()

    racing = _RacingConnection(conn, other)
    order = cc.reserve(racing, "o1", "sku1", "u1", 2, 10.0)
    other.close()
    assert racing.attempts == 2, "stale version must be rejected and retried"
    assert order.status == "RESERVED"
    assert _sku_row(conn) == (3, 2)
    conn.close()


def test_reserve_rolls_back_stock_on_insert_failure() -> None:
    conn = _fresh(5)
    conn.execute(
        "CREATE TRIGGER block_orders BEFORE INSERT ON orders WHEN NEW.order_id = 'o_bad' "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        cc.reserve(conn, "o_bad", "sku1", "u1", 2, 10.0)
    assert _sku_row(conn) == (5, 0)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    conn.execute("DROP TRIGGER block_orders")
    conn.commit()
    order = cc.reserve(conn, "o_bad", "sku1", "u1", 2, 10.0)
    assert order.status == "RESERVED"
    assert _sku_row(conn) == (3, 1)


def test_reserve_concurrent_no_oversell(tmp_path: Path) -> None:
    db = tmp_path / "shop.db"
    setup = sqlite3.connect(str(db), timeout=30.0)
    setup.execute("PRAGMA journal_mode = WAL")
    cc.init_db(setup)
    cc.add_sku(setup, "sku1", 10)
    setup.close()
    barrier = threading.Barrier(8)

    def worker(i: int) -> str:
        conn = sqlite3.connect(str(db), timeout=30.0)
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            barrier.wait()
            cc.reserve(conn, f"o-{i}", "sku1", f"u-{i}", 2, 100.0 + i)
            return "ok"
        except cc.OutOfStock:
            return "oos"
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    assert results.count("ok") == 5
    assert results.count("oos") == 3
    check = sqlite3.connect(str(db))
    assert _sku_row(check) == (0, 5)
    assert check.execute("SELECT COUNT(*) FROM orders WHERE status = 'RESERVED'").fetchone()[0] == 5
    check.close()


def test_reserve_multiple_skus_isolated() -> None:
    conn = _fresh(5)
    cc.add_sku(conn, "sku2", 3)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 1.0)
    cc.reserve(conn, "o2", "sku2", "u2", 3, 1.0)
    assert _sku_row(conn, "sku1") == (3, 1)
    assert _sku_row(conn, "sku2") == (0, 1)
    with pytest.raises(cc.OutOfStock):
        cc.reserve(conn, "o3", "sku2", "u1", 1, 2.0)
    assert _sku_row(conn, "sku1") == (3, 1)
    assert _sku_row(conn, "sku2") == (0, 1)


# -- pay ---------------------------------------------------------------------
def test_pay_success_and_status_transition() -> None:
    conn = _fresh(5)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 10.0, hold_sec=60)
    paid = cc.pay(conn, "o1", 69.999)
    assert paid == cc.Order("o1", "sku1", "u1", 2, "PAID", 10.0, 70.0)
    assert cc.get_order(conn, "o1").status == "PAID"
    assert conn.execute("SELECT status, expires_at FROM orders WHERE order_id = 'o1'").fetchone() == ("PAID", 70.0)
    assert _sku_row(conn) == (3, 1)
    with pytest.raises(cc.InvalidTransition):
        cc.pay(conn, "o1", 11.0)


def test_pay_expired_boundary_and_remains_reserved() -> None:
    conn = _fresh(5)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 10.0, hold_sec=60)
    with pytest.raises(cc.OrderExpired):
        cc.pay(conn, "o1", 70.0)
    assert cc.get_order(conn, "o1").status == "RESERVED"
    assert _sku_row(conn) == (3, 1)
    with pytest.raises(cc.OrderExpired):
        cc.pay(conn, "o1", 70.5)
    assert cc.get_order(conn, "o1").status == "RESERVED"
    assert cc.release_expired(conn, 70.0) == ["o1"]
    with pytest.raises(cc.InvalidTransition):
        cc.pay(conn, "o1", 70.0)
    with pytest.raises(cc.InvalidTransition):
        cc.pay(conn, "o1", 10.0)
    assert cc.get_order(conn, "o1").status == "EXPIRED"


def test_pay_unknown_order_and_validation() -> None:
    conn = _fresh(5)
    with pytest.raises(cc.UnknownOrder):
        cc.pay(conn, "o_missing", 1.0)
    for bad_id in ("", "  ", None, 7):
        with pytest.raises(ValueError):
            cc.pay(conn, bad_id, 1.0)
    cc.reserve(conn, "o1", "sku1", "u1", 1, 10.0, hold_sec=60)
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "5", None):
        with pytest.raises(ValueError):
            cc.pay(conn, "o1", bad_now)
    assert cc.get_order(conn, "o1").status == "RESERVED"
    with pytest.raises(cc.UnknownOrder):
        cc.pay(conn, "o_missing", 5.0)


# -- release_expired ---------------------------------------------------------
def test_release_expired_boundary_and_sorted_ids() -> None:
    conn = _fresh(10)
    cc.add_sku(conn, "sku2", 10)
    cc.reserve(conn, "o-2", "sku1", "u1", 1, 100.0, hold_sec=10)
    cc.reserve(conn, "o-10", "sku1", "u2", 2, 100.0, hold_sec=10)
    cc.reserve(conn, "o-3", "sku2", "u3", 4, 100.0, hold_sec=20)
    assert cc.release_expired(conn, 109.999) == []
    assert cc.release_expired(conn, 110.0) == ["o-10", "o-2"]
    assert _sku_row(conn, "sku1") == (10, 4)
    assert _sku_row(conn, "sku2") == (6, 1)
    assert cc.release_expired(conn, 110.0) == []
    assert cc.release_expired(conn, 119.999) == []
    assert cc.release_expired(conn, 120.0) == ["o-3"]
    assert _sku_row(conn, "sku2") == (10, 2)


def test_release_expired_ignores_paid_and_future_and_idempotent() -> None:
    conn = _fresh(10)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 0.0, hold_sec=10)
    cc.reserve(conn, "o2", "sku1", "u2", 3, 0.0, hold_sec=10)
    cc.reserve(conn, "o3", "sku1", "u3", 1, 5.0, hold_sec=10)
    cc.pay(conn, "o2", 9.0)
    assert cc.release_expired(conn, 10.0) == ["o1"]
    assert cc.get_order(conn, "o1").status == "EXPIRED"
    assert cc.get_order(conn, "o2").status == "PAID"
    assert cc.get_order(conn, "o3").status == "RESERVED"
    assert _sku_row(conn) == (6, 4)
    assert cc.release_expired(conn, 1000.0) == ["o3"]
    assert _sku_row(conn) == (7, 5)
    assert cc.release_expired(conn, 1000.0) == []
    assert _sku_row(conn) == (7, 5)
    assert cc.get_order(conn, "o2").status == "PAID"


def test_release_expired_releases_stock_for_resale() -> None:
    conn = _fresh(4)
    cc.reserve(conn, "o1", "sku1", "u1", 4, 0.0, hold_sec=5)
    with pytest.raises(cc.OutOfStock):
        cc.reserve(conn, "o2", "sku1", "u2", 1, 1.0)
    assert cc.release_expired(conn, 5.0) == ["o1"]
    again = cc.reserve(conn, "o2", "sku1", "u2", 4, 6.0)
    assert again.status == "RESERVED"
    assert _sku_row(conn) == (0, 3)


def test_release_expired_validation_and_rollback() -> None:
    conn = _fresh(10)
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "10", None):
        with pytest.raises(ValueError):
            cc.release_expired(conn, bad_now)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 0.0, hold_sec=10)
    cc.reserve(conn, "o2", "sku1", "u2", 3, 0.0, hold_sec=10)
    assert _sku_row(conn) == (5, 2)
    conn.execute(
        "CREATE TRIGGER block_expire BEFORE UPDATE ON orders "
        "WHEN NEW.order_id = 'o2' AND NEW.status = 'EXPIRED' "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        cc.release_expired(conn, 10.0)
    assert cc.get_order(conn, "o1").status == "RESERVED"
    assert cc.get_order(conn, "o2").status == "RESERVED"
    assert _sku_row(conn) == (5, 2)
    conn.execute("DROP TRIGGER block_expire")
    conn.commit()
    assert cc.release_expired(conn, 10.0) == ["o1", "o2"]
    assert _sku_row(conn) == (10, 4)


# -- UserRateLimiter ---------------------------------------------------------
def test_rate_limiter_window_retry_and_rolling() -> None:
    lim = cc.UserRateLimiter(limit=2, window_sec=60.0)
    assert lim.limit == 2 and lim.window_sec == 60.0
    assert lim.allow("u1", 0.0) == (True, 0)
    assert lim.allow("u1", 10.0) == (True, 0)
    assert lim.allow("u1", 20.0) == (False, 40000)
    assert lim.allow("u1", 59.9) == (False, 100)
    assert lim.allow("u1", 59.999) == (False, 1)
    assert lim.allow("u1", 60.0) == (True, 0)
    assert lim.allow("u1", 60.0) == (False, 10000)
    assert lim.allow("u1", 70.0) == (True, 0)
    assert lim.allow("u1", 71.0) == (False, 49000)
    assert lim.allow("u1", 72.0) == (False, 48000)


def test_rate_limiter_isolation_and_duplicates() -> None:
    lim = cc.UserRateLimiter(limit=2, window_sec=30.0)
    assert lim.allow("u1", 100.0) == (True, 0)
    assert lim.allow("u2", 100.0) == (True, 0)
    assert lim.allow("u1", 100.0) == (True, 0)
    assert lim.allow("u1", 100.5) == (False, 29500)
    assert lim.allow("u2", 100.5) == (True, 0)
    assert lim.allow("u3", 100.5) == (True, 0)
    assert lim.allow("u1", 130.0) == (True, 0)
    single = cc.UserRateLimiter(1, 10.0)
    assert single.allow("u1", 0.0) == (True, 0)
    assert single.allow("u1", 0.0) == (False, 10000)
    assert single.allow("u1", 10.0) == (True, 0)
    fractional = cc.UserRateLimiter(limit=1, window_sec=60.0)
    assert fractional.allow("u1", 0.0) == (True, 0)
    assert fractional.allow("u1", 10.0005) == (False, 50000)


def test_rate_limiter_rejected_does_not_extend_window() -> None:
    lim = cc.UserRateLimiter(limit=1, window_sec=60.0)
    assert lim.allow("u1", 0.0) == (True, 0)
    for now in (10.0, 20.0, 30.0, 59.0):
        ok, retry_ms = lim.allow("u1", now)
        assert ok is False
        assert retry_ms == int(round((60.0 - now) * 1000))
    assert lim.allow("u1", 60.0) == (True, 0)
    assert lim.allow("u1", 60.0) == (False, 60000)
    assert lim.allow("u1", 119.999) == (False, 1)
    assert lim.allow("u1", 120.0) == (True, 0)


def test_rate_limiter_retry_uses_earliest_admission() -> None:
    lim = cc.UserRateLimiter(limit=2, window_sec=60.0)
    assert lim.allow("u1", 10.0) == (True, 0)
    assert lim.allow("u1", 5.0) == (True, 0)
    assert lim.allow("u1", 12.0) == (False, 53000)
    assert lim.allow("u1", 64.999) == (False, 1)
    assert lim.allow("u1", 65.0) == (True, 0)


def test_rate_limiter_validation() -> None:
    for bad_limit in (0, -1, True, False, 1.5, "1", None):
        with pytest.raises(ValueError):
            cc.UserRateLimiter(bad_limit, 60.0)
    for bad_window in (0, -1.0, float("nan"), float("inf"), float("-inf"), True, "60", None):
        with pytest.raises(ValueError):
            cc.UserRateLimiter(1, bad_window)
    lim = cc.UserRateLimiter(1, 10.0)
    for bad_user in ("", "  ", None, 5):
        with pytest.raises(ValueError):
            lim.allow(bad_user, 1.0)
    for bad_now in (float("nan"), float("inf"), float("-inf"), True, "1", None):
        with pytest.raises(ValueError):
            lim.allow("u1", bad_now)
    with_int_window = cc.UserRateLimiter(1, 10)
    assert with_int_window.allow("u1", 0) == (True, 0)
    assert with_int_window.allow("u1", 9) == (False, 1000)
    assert with_int_window.allow("u1", 10) == (True, 0)


# -- required_concurrency ----------------------------------------------------
def test_required_concurrency_formula_and_rounding() -> None:
    assert cc.required_concurrency(1000, 50) == 72
    assert cc.required_concurrency(700, 100) == 100
    assert cc.required_concurrency(700, 100, headroom=0.7) == 100
    assert cc.required_concurrency(21, 100) == 3
    assert cc.required_concurrency(1000, 50, headroom=1.0) == 50
    assert cc.required_concurrency(500, 200, headroom=0.5) == 200
    assert cc.required_concurrency(1, 0.001) == 1
    assert isinstance(cc.required_concurrency(1, 1), int)


def test_required_concurrency_boundaries_and_min_one() -> None:
    assert cc.required_concurrency(0, 50) == 1
    assert cc.required_concurrency(0.0, 0.001, headroom=1.0) == 1
    assert cc.required_concurrency(14, 50) == 1
    assert cc.required_concurrency(10, 70) == 1
    assert cc.required_concurrency(20, 70) == 2
    assert cc.required_concurrency(7, 100) == 1
    assert cc.required_concurrency(7, 100, headroom=1.0) == 1
    assert cc.required_concurrency(8, 100, headroom=1.0) == 1
    assert cc.required_concurrency(11, 100, headroom=1.0) == 2


def test_required_concurrency_validation() -> None:
    for bad_rps in (-1, -0.001, float("nan"), float("inf"), float("-inf"), True, "10", None):
        with pytest.raises(ValueError):
            cc.required_concurrency(bad_rps, 50)
    for bad_latency in (0, -5, float("nan"), float("inf"), float("-inf"), True, "50", None):
        with pytest.raises(ValueError):
            cc.required_concurrency(10, bad_latency)
    for bad_headroom in (0, 0.0, -0.5, 1.0001, float("nan"), float("inf"), float("-inf"),
                         True, False, "0.7", None):
        with pytest.raises(ValueError):
            cc.required_concurrency(10, 50, headroom=bad_headroom)


# -- shed_load ---------------------------------------------------------------
def test_shed_load_priority_ranking_and_dropped_order() -> None:
    requests = [
        {"id": "a", "priority": 1, "seq": 1},
        {"id": "b", "priority": 3, "seq": 2},
        {"id": "c", "priority": 1, "seq": 0},
        {"id": "d", "priority": 5, "seq": 4},
        {"id": "e", "priority": 3, "seq": 1},
    ]
    accepted, dropped = cc.shed_load(requests, 2)
    assert accepted == ["d", "e"]
    assert dropped == ["b", "c", "a"]
    accepted3, dropped3 = cc.shed_load(requests, 3)
    assert accepted3 == ["d", "e", "b"]
    assert dropped3 == ["c", "a"]
    accepted4, dropped4 = cc.shed_load(requests, 4)
    assert accepted4 == ["d", "e", "b", "c"]
    assert dropped4 == ["a"]
    assert [r["id"] for r in requests] == ["a", "b", "c", "d", "e"]
    assert requests[0] == {"id": "a", "priority": 1, "seq": 1}


def test_shed_load_all_accepted_keeps_input_order_and_edges() -> None:
    requests = [
        {"id": "a", "priority": 1, "seq": 9},
        {"id": "b", "priority": 9, "seq": 0},
        {"id": "c", "priority": 5, "seq": 5},
    ]
    assert cc.shed_load(requests, 3) == (["a", "b", "c"], [])
    assert cc.shed_load(requests, 5) == (["a", "b", "c"], [])
    assert cc.shed_load([], 1) == ([], [])
    assert cc.shed_load([], 100) == ([], [])
    assert cc.shed_load([{"id": "x", "priority": 0, "seq": 0}], 1) == (["x"], [])


def test_shed_load_tie_stability_and_negative_values() -> None:
    requests = [
        {"id": "first", "priority": 2, "seq": 1},
        {"id": "second", "priority": 2, "seq": 1},
        {"id": "third", "priority": 2, "seq": 1},
    ]
    assert cc.shed_load(requests, 2) == (["first", "second"], ["third"])
    assert cc.shed_load(requests, 1) == (["first"], ["second", "third"])
    negatives = [
        {"id": "n1", "priority": -1, "seq": -5},
        {"id": "n2", "priority": -1, "seq": -2},
        {"id": "n3", "priority": -3, "seq": 0},
    ]
    assert cc.shed_load(negatives, 2) == (["n1", "n2"], ["n3"])
    dup = [{"id": "dup", "priority": 1, "seq": 0}, {"id": "dup", "priority": 2, "seq": 0}]
    assert cc.shed_load(dup, 1) == (["dup"], ["dup"])


def test_shed_load_validation() -> None:
    good = [{"id": "a", "priority": 1, "seq": 0}]
    for bad_cap in (0, -1, True, False, 1.5, "2", None):
        with pytest.raises(ValueError):
            cc.shed_load(good, bad_cap)
    for bad_requests in (None, {"id": "a"}, "abc", tuple(good), (r for r in good)):
        with pytest.raises(ValueError):
            cc.shed_load(bad_requests, 1)  # type: ignore[arg-type]
    bad_items = (
        [None], ["x"], [{}], [{"id": "a", "priority": 1}], [{"id": "a", "seq": 0}],
        [{"id": "a", "priority": True, "seq": 0}], [{"id": "a", "priority": 1, "seq": False}],
        [{"id": "a", "priority": 1.5, "seq": 0}], [{"id": "a", "priority": "1", "seq": 0}],
        [{"id": "", "priority": 1, "seq": 0}], [{"id": "  ", "priority": 1, "seq": 0}],
        [{"id": 7, "priority": 1, "seq": 0}],
        good + [{"id": "b", "priority": 1}],
    )
    for bad_item in bad_items:
        with pytest.raises(ValueError):
            cc.shed_load(list(bad_item), 5)  # type: ignore[arg-type]


# -- end to end --------------------------------------------------------------
def test_flash_sale_lifecycle_end_to_end() -> None:
    conn = _fresh(5)
    cc.add_sku(conn, "sku2", 2)
    limiter = cc.UserRateLimiter(limit=2, window_sec=60.0)
    assert limiter.allow("u1", 1000.0) == (True, 0)
    cc.reserve(conn, "o1", "sku1", "u1", 2, 1000.0, hold_sec=30)
    assert limiter.allow("u1", 1005.0) == (True, 0)
    cc.reserve(conn, "o2", "sku1", "u1", 2, 1005.0, hold_sec=30)
    assert limiter.allow("u1", 1010.0)[0] is False
    assert cc.pay(conn, "o1", 1020.0).status == "PAID"
    assert cc.release_expired(conn, 1035.0) == ["o2"]
    assert _sku_row(conn) == (3, 3)
    assert limiter.allow("u1", 1060.0) == (True, 0)
    order = cc.reserve(conn, "o3", "sku1", "u1", 3, 1060.0)
    assert order.expires_at == 1360.0
    assert _sku_row(conn) == (0, 4)
    with pytest.raises(cc.OutOfStock):
        cc.reserve(conn, "o4", "sku1", "u2", 1, 1061.0)
    assert cc.required_concurrency(1000, 50) == 72
    burst = [{"id": f"req-{i}", "priority": i % 3, "seq": i} for i in range(10)]
    accepted, dropped = cc.shed_load(burst, 4)
    assert accepted == ["req-2", "req-5", "req-8", "req-1"]
    assert len(dropped) == 6
    assert cc.release_expired(conn, 2000.0) == ["o3"]
    assert _sku_row(conn) == (3, 5)
