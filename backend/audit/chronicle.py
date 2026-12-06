"""编年审计服务里的开次留痕。

口径（gd_f01 主链路 · 甲写法，唯一写路径）：
开次时「达线门槛校验 + 正式机次行写入 + 编年开次留痕」必须使用同一个
sqlite 连接/事务。门槛未过则在任何 INSERT 之前返回，机次册与编年同时零行；
达线后两行同事务提交，任一失败一起回滚。

本模块不自行开关连接：``record_open_trace`` 接收 furnace 开次事务里的
``conn``，保证留痕与机次行原子落库——绝不另起一条写路径（避免草案/册各长一行）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.db.connection import UTC_FMT, fetch_all, fetch_one

VERDICT_OPENED = "opened"
VERDICT_REJECTED = "rejected"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def record_open_trace(
    conn: sqlite3.Connection,
    *,
    trace_code: str,
    furnace_lane: str,
    threshold_celsius: float,
    run_id: int | None = None,
    operator_id: int | None = None,
    operator_name: str | None = None,
    temperature_celsius: float | None = None,
    target_celsius: float | None = None,
    verdict: str = VERDICT_OPENED,
    reason: str | None = None,
) -> dict[str, Any]:
    """在调用方事务内插入一条开次编年留痕，返回新行字典。"""
    cur = conn.execute(
        "INSERT INTO open_chronicle (trace_code, run_id, furnace_lane, operator_id,"
        " operator_name, temperature_celsius, target_celsius, threshold_celsius,"
        " verdict, reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            trace_code,
            run_id,
            furnace_lane,
            operator_id,
            operator_name,
            temperature_celsius,
            target_celsius,
            threshold_celsius,
            verdict,
            reason,
            _utc_now(),
        ),
    )
    trace_id = int(cur.lastrowid)
    row = fetch_one(conn, "SELECT * FROM open_chronicle WHERE id = ?", (trace_id,))
    return row or {"id": trace_id, "trace_code": trace_code, "verdict": verdict}


def list_open_traces(trace_code: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    from backend.db.connection import get_connection

    conn = get_connection()
    try:
        if trace_code:
            return fetch_all(
                conn,
                "SELECT * FROM open_chronicle WHERE trace_code = ? ORDER BY id DESC LIMIT ?",
                (trace_code, limit),
            )
        return fetch_all(conn, "SELECT * FROM open_chronicle ORDER BY id DESC LIMIT ?", (limit,))
    finally:
        conn.close()


def count_open_traces(trace_code: str | None = None, verdict: str = VERDICT_OPENED) -> int:
    from backend.db.connection import get_connection

    conn = get_connection()
    try:
        if trace_code:
            row = fetch_one(
                conn,
                "SELECT COUNT(*) AS c FROM open_chronicle WHERE trace_code = ? AND verdict = ?",
                (trace_code, verdict),
            )
        else:
            row = fetch_one(
                conn,
                "SELECT COUNT(*) AS c FROM open_chronicle WHERE verdict = ?",
                (verdict,),
            )
        return int(row["c"]) if row else 0
    finally:
        conn.close()
