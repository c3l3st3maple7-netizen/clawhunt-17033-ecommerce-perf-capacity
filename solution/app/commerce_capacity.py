"""E-commerce flash-sale capacity engineering (Harbor task #17033).

Public API
----------
Constants: MAX_CAS_RETRIES, DEFAULT_HOLD_SEC
Exceptions: UnknownSku, UnknownOrder, OutOfStock, DuplicateOrder, InvalidTransition,
            OrderExpired, CASExhausted
Data: Order (frozen dataclass)
Functions: init_db(conn), add_sku(conn, sku_id, stock), get_order(conn, order_id),
           reserve(conn, order_id, sku_id, user_id, qty, now, hold_sec=DEFAULT_HOLD_SEC) -> Order,
           pay(conn, order_id, now) -> Order, release_expired(conn, now) -> list[str],
           required_concurrency(target_rps, avg_latency_ms, headroom=0.7) -> int,
           shed_load(requests, capacity) -> tuple[list[str], list[str]]
Classes: UserRateLimiter(limit, window_sec).allow(user_id, now) -> tuple[bool, int]
"""
from __future__ import annotations

import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_CAS_RETRIES = 50
DEFAULT_HOLD_SEC = 300.0


class UnknownSku(KeyError):
    """Raised when an SKU does not exist."""


class UnknownOrder(KeyError):
    """Raised when an order does not exist."""


class OutOfStock(ValueError):
    """Raised when the SKU stock cannot cover the requested quantity."""


class DuplicateOrder(ValueError):
    """Raised when an order id has already been used."""


class InvalidTransition(ValueError):
    """Raised when an order status does not allow the requested action."""


class OrderExpired(ValueError):
    """Raised when a reservation is paid at or after its hold expiry."""


class CASExhausted(RuntimeError):
    """Raised when the optimistic-lock retry loop could not commit an update."""


@dataclass(frozen=True)
class Order:
    order_id: str
    sku_id: str
    user_id: str
    qty: int
    status: str
    created_at: float
    expires_at: float


_SCHEMA = """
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
"""


def _require_id(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return int(value)


def _require_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.commit()


def add_sku(conn: sqlite3.Connection, sku_id: str, stock: int) -> None:
    sku = _require_id(sku_id, "sku_id")
    quantity = _require_int(stock, "stock")
    if quantity < 0:
        raise ValueError("stock must be >= 0")
    exists = conn.execute("SELECT 1 FROM skus WHERE sku_id = ?", (sku,)).fetchone()
    if exists is not None:
        raise ValueError(f"sku {sku} already exists")
    conn.execute("INSERT INTO skus (sku_id, stock, version) VALUES (?, ?, 0)", (sku, quantity))
    conn.commit()


def get_order(conn: sqlite3.Connection, order_id: str) -> Order:
    oid = _require_id(order_id, "order_id")
    row = conn.execute(
        "SELECT order_id, sku_id, user_id, qty, status, created_at, expires_at "
        "FROM orders WHERE order_id = ?",
        (oid,),
    ).fetchone()
    if row is None:
        raise UnknownOrder(oid)
    return Order(
        order_id=str(row[0]),
        sku_id=str(row[1]),
        user_id=str(row[2]),
        qty=int(row[3]),
        status=str(row[4]),
        created_at=float(row[5]),
        expires_at=float(row[6]),
    )


def reserve(
    conn: sqlite3.Connection,
    order_id: str,
    sku_id: str,
    user_id: str,
    qty: int,
    now: float,
    hold_sec: float = DEFAULT_HOLD_SEC,
) -> Order:
    oid = _require_id(order_id, "order_id")
    sku = _require_id(sku_id, "sku_id")
    user = _require_id(user_id, "user_id")
    quantity = _require_int(qty, "qty")
    if quantity <= 0:
        raise ValueError("qty must be > 0")
    now_value = _require_number(now, "now")
    hold_value = _require_number(hold_sec, "hold_sec")
    if hold_value <= 0:
        raise ValueError("hold_sec must be > 0")
    exists = conn.execute("SELECT 1 FROM orders WHERE order_id = ?", (oid,)).fetchone()
    if exists is not None:
        raise DuplicateOrder(oid)
    expires_at = now_value + hold_value
    try:
        for _ in range(MAX_CAS_RETRIES):
            row = conn.execute("SELECT stock, version FROM skus WHERE sku_id = ?", (sku,)).fetchone()
            if row is None:
                raise UnknownSku(sku)
            stock_now = int(row[0])
            version = int(row[1])
            if stock_now < quantity:
                raise OutOfStock(f"sku {sku} has {stock_now} < {quantity}")
            cursor = conn.execute(
                "UPDATE skus SET stock = stock - ?, version = version + 1 "
                "WHERE sku_id = ? AND version = ? AND stock >= ?",
                (quantity, sku, version, quantity),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "INSERT INTO orders (order_id, sku_id, user_id, qty, status, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?, 'RESERVED', ?, ?)",
                    (oid, sku, user, quantity, now_value, expires_at),
                )
                conn.commit()
                return get_order(conn, oid)
            conn.rollback()
        raise CASExhausted(f"could not reserve {sku} after {MAX_CAS_RETRIES} attempts")
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        if conn.execute("SELECT 1 FROM orders WHERE order_id = ?", (oid,)).fetchone() is not None:
            raise DuplicateOrder(oid) from exc
        raise
    except Exception:
        conn.rollback()
        raise


def pay(conn: sqlite3.Connection, order_id: str, now: float) -> Order:
    oid = _require_id(order_id, "order_id")
    now_value = _require_number(now, "now")
    order = get_order(conn, oid)
    if order.status != "RESERVED":
        raise InvalidTransition(f"order {oid} is {order.status}")
    if now_value >= order.expires_at:
        raise OrderExpired(f"order {oid} expired at {order.expires_at}")
    try:
        cursor = conn.execute(
            "UPDATE orders SET status = 'PAID' WHERE order_id = ? AND status = 'RESERVED'",
            (oid,),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            current = get_order(conn, oid)
            raise InvalidTransition(f"order {oid} is {current.status}")
        conn.commit()
    except InvalidTransition:
        raise
    except Exception:
        conn.rollback()
        raise
    return get_order(conn, oid)


def release_expired(conn: sqlite3.Connection, now: float) -> list[str]:
    now_value = _require_number(now, "now")
    try:
        rows = conn.execute(
            "SELECT order_id, sku_id, qty FROM orders "
            "WHERE status = 'RESERVED' AND expires_at <= ? ORDER BY order_id",
            (now_value,),
        ).fetchall()
        released: list[str] = []
        for order_raw, sku_raw, qty_raw in rows:
            oid = str(order_raw)
            cursor = conn.execute(
                "UPDATE orders SET status = 'EXPIRED' WHERE order_id = ? AND status = 'RESERVED'",
                (oid,),
            )
            if cursor.rowcount == 1:
                conn.execute(
                    "UPDATE skus SET stock = stock + ?, version = version + 1 WHERE sku_id = ?",
                    (int(qty_raw), str(sku_raw)),
                )
                released.append(oid)
        conn.commit()
        return released
    except Exception:
        conn.rollback()
        raise


class UserRateLimiter:
    """Sliding-log per-user purchase limiter."""

    def __init__(self, limit: int, window_sec: float) -> None:
        limit_value = _require_int(limit, "limit")
        if limit_value <= 0:
            raise ValueError("limit must be > 0")
        window_value = _require_number(window_sec, "window_sec")
        if window_value <= 0:
            raise ValueError("window_sec must be > 0")
        self.limit = limit_value
        self.window_sec = window_value
        self._log: dict[str, list[float]] = {}

    def allow(self, user_id: str, now: float) -> tuple[bool, int]:
        user = _require_id(user_id, "user_id")
        now_value = _require_number(now, "now")
        cutoff = now_value - self.window_sec
        entries = [t for t in self._log.get(user, []) if t > cutoff]
        if len(entries) >= self.limit:
            self._log[user] = entries
            oldest = min(entries)
            retry_ms = int(math.ceil(round((oldest + self.window_sec - now_value) * 1000.0, 6)))
            return False, max(1, retry_ms)
        entries.append(now_value)
        self._log[user] = entries
        return True, 0


def required_concurrency(target_rps: float, avg_latency_ms: float, headroom: float = 0.7) -> int:
    rps = _require_number(target_rps, "target_rps")
    if rps < 0:
        raise ValueError("target_rps must be >= 0")
    latency = _require_number(avg_latency_ms, "avg_latency_ms")
    if latency <= 0:
        raise ValueError("avg_latency_ms must be > 0")
    head = _require_number(headroom, "headroom")
    if not (0 < head <= 1):
        raise ValueError("headroom must be in (0, 1]")
    if rps == 0:
        return 1
    raw = rps * (latency / 1000.0) / head
    return max(1, int(math.ceil(round(raw, 9))))


def shed_load(requests: list[dict[str, Any]], capacity: int) -> tuple[list[str], list[str]]:
    cap = _require_int(capacity, "capacity")
    if cap <= 0:
        raise ValueError("capacity must be > 0")
    if not isinstance(requests, list):
        raise ValueError("requests must be a list")
    validated: list[tuple[int, int, str]] = []
    for index, request in enumerate(requests):
        if not isinstance(request, Mapping):
            raise ValueError(f"requests[{index}] must be a mapping")
        for key in ("id", "priority", "seq"):
            if key not in request:
                raise ValueError(f"requests[{index}] is missing {key}")
        req_id = _require_id(request["id"], f"requests[{index}].id")
        priority = _require_int(request["priority"], f"requests[{index}].priority")
        seq = _require_int(request["seq"], f"requests[{index}].seq")
        validated.append((priority, seq, req_id))
    if len(validated) <= cap:
        return [item[2] for item in validated], []
    ranked = sorted(validated, key=lambda item: (-item[0], item[1]))
    accepted = [item[2] for item in ranked[:cap]]
    dropped = [item[2] for item in ranked[cap:]]
    return accepted, dropped
