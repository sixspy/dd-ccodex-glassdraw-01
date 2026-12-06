from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.audit import chronicle as chronicle_svc
from backend.config import FURNACE_MIN_CELSIUS
from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection
from backend.stubs.registry import run_cut_checks

# 炉温达线门槛（℃）：炉线实测温度低于此线，禁止开立拉管机次（gd_f01 主链路）
MIN_FURNACE_CELSIUS = FURNACE_MIN_CELSIUS


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _measured_line_temperature(payload: dict[str, Any]) -> float:
    """开次所依据的炉温：优先实测峰值，兼容实测温度字段，缺省回退目标温。"""
    for key in ("actual_peak_celsius", "temperature_celsius", "measured_celsius"):
        if payload.get(key) is not None:
            return _as_float(payload[key], default=_as_float(payload.get("target_celsius"), 0.0))
    return _as_float(payload.get("target_celsius"), 0.0)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def list_runs(status: str | None = None) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        if status:
            return fetch_all(conn, "SELECT * FROM furnace_runs WHERE batch_status = ? ORDER BY id DESC", (status,))
        return fetch_all(conn, "SELECT * FROM furnace_runs ORDER BY id DESC LIMIT 200")
    finally:
        conn.close()


def get_run(run_id: int) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        return fetch_one(conn, "SELECT * FROM furnace_runs WHERE id = ?", (run_id,))
    finally:
        conn.close()


def wizard_validate_step(run_id: int | None, step: int, payload: dict[str, Any]) -> dict[str, Any]:
    """多步向导逐步校验：炉_lane → 目标温 → 拉速 → 开次确认。"""
    issues: list[str] = []
    if step == 1:
        lane = str(payload.get("furnace_lane", "")).strip()
        if not lane:
            issues.append("请选择炉 Lane")
        maint = _active_maint_for_lane(lane) if lane else None
        if maint:
            issues.append(f"检修牌未摘：{maint['plate_code']}")
    elif step == 2:
        target = float(payload.get("target_celsius", 0))
        if target < MIN_FURNACE_CELSIUS:
            issues.append(f"目标炉温不得低于 {MIN_FURNACE_CELSIUS}℃")
    elif step == 3:
        speed = float(payload.get("draw_speed_mm_min", 0))
        if speed <= 0 or speed > 40:
            issues.append("拉速须在 0～40 mm/min 合理区间")
        if run_id:
            run = get_run(run_id)
            if run and run.get("batch_status") == "closed":
                issues.append("机次已结批，禁止手改拉速")
    elif step == 4:
        peak = payload.get("actual_peak_celsius")
        if peak is not None and float(peak) < MIN_FURNACE_CELSIUS:
            issues.append("炉温未达线，禁止开拉管机次")
    return {"step": step, "ok": not issues, "issues": issues}


def create_run_draft(
    payload: dict[str, Any], operator_id: int | None, operator_name: str | None = None
) -> dict[str, Any]:
    """开次唯一写路径（甲口径）：达线门槛 + 正式机次行 + 编年留痕同一事务。

    - 门槛未过（实测炉温 < MIN_FURNACE_CELSIUS）或检修牌未摘：在任何 INSERT
      之前返回失败，机次册 furnace_runs 与编年 open_chronicle 均零行；
    - 达线后在同一连接内写入机次行与开次留痕并一次提交，任一失败整体回滚；
    - run_code 唯一约束兜底并发同号：败者得到 code=run_code_conflict（路由 409），
      不会出现两个会话各拿一个机次号。

    不提供/不混用影子草案写路径（乙写法），避免草案与机次册各长一行。
    """
    conn = get_connection()
    try:
        code = str(payload.get("run_code") or "").strip() or _next_run_code(conn)
        lane = str(payload.get("furnace_lane") or "").strip()
        if not lane:
            return {"ok": False, "code": "missing_lane", "reason": "请选择炉线"}

        if operator_name is None and operator_id is not None:
            user = fetch_one(
                conn, "SELECT display_name, username FROM users WHERE id = ?", (operator_id,)
            )
            if user:
                operator_name = user.get("display_name") or user.get("username")

        # 1) 检修牌占位检查（与开次同一连接，读到的就是当前库状态）
        maint = fetch_one(
            conn,
            "SELECT * FROM maint_plates WHERE furnace_lane = ? AND active = 1 LIMIT 1",
            (lane,),
        )
        if maint:
            return {
                "ok": False,
                "code": "maint_plate",
                "reason": f"检修牌未摘禁开拉管机次：{maint['plate_code']}",
                "plate": maint,
            }

        # 2) 达线门槛：以炉线实测温度为准（冷炉夹具为 120℃，在线下）
        target_celsius = _as_float(payload.get("target_celsius"), 0.0)
        line_temperature = _measured_line_temperature(payload)
        if line_temperature < MIN_FURNACE_CELSIUS:
            return {
                "ok": False,
                "code": "temperature_below_line",
                "reason": (
                    f"炉温未达线，禁止开拉管机次（实测 {line_temperature:g}℃ "
                    f"< 达线门槛 {MIN_FURNACE_CELSIUS:g}℃）"
                ),
                "temperature_celsius": line_temperature,
                "threshold_celsius": MIN_FURNACE_CELSIUS,
            }

        # 3) 十五切口注册表的只读钩子（与真实门槛同口径，保留 cuts 契约）
        cuts = run_cut_checks(
            "open_draw_run",
            {
                "lane": lane,
                "target_celsius": target_celsius,
                "actual_peak_celsius": line_temperature,
            },
        )
        blocking = [c for c in cuts if c.get("block")]
        if blocking:
            return {
                "ok": False,
                "code": "cut_blocked",
                "reason": "炉温未达线，禁止开拉管机次",
                "cuts": blocking,
            }

        # 4) 同一事务写入正式机次行 + 编年开次留痕（甲：成则同成，败则同撤）
        try:
            conn.execute(
                "INSERT INTO furnace_runs (run_code, furnace_lane, target_celsius,"
                " actual_peak_celsius, draw_speed_mm_min, batch_status, maint_plate_on,"
                " operator_id, notes, opened_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    code,
                    lane,
                    target_celsius,
                    line_temperature,
                    _as_float(payload.get("draw_speed_mm_min"), 12.0),
                    "active",
                    0,
                    operator_id,
                    payload.get("notes", ""),
                    _utc_now(),
                ),
            )
            run_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            chronicle_svc.record_open_trace(
                conn,
                trace_code=code,
                run_id=run_id,
                furnace_lane=lane,
                operator_id=operator_id,
                operator_name=operator_name,
                temperature_celsius=line_temperature,
                target_celsius=target_celsius,
                threshold_celsius=MIN_FURNACE_CELSIUS,
                verdict=chronicle_svc.VERDICT_OPENED,
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # 并发同号撞 UNIQUE(run_code)：整段撤销，不留机次行/留痕，交给路由 409
            conn.rollback()
            existing = fetch_one(conn, "SELECT * FROM furnace_runs WHERE run_code = ?", (code,))
            return {
                "ok": False,
                "code": "run_code_conflict",
                "reason": f"机次号 {code} 已被占用，并发开次冲突，请勿重复提交",
                "existing_run": existing,
            }

        row = fetch_one(conn, "SELECT * FROM furnace_runs WHERE run_code = ?", (code,))
        trace = fetch_one(
            conn,
            "SELECT * FROM open_chronicle WHERE trace_code = ? ORDER BY id DESC LIMIT 1",
            (code,),
        )
        return {"ok": True, "run": row, "trace": trace}
    finally:
        conn.close()


def update_run_speed(run_id: int, draw_speed: float) -> dict[str, Any]:
    run = get_run(run_id)
    if not run:
        return {"ok": False, "reason": "机次不存在"}
    if run["batch_status"] == "closed":
        return {"ok": False, "reason": "机次结批后禁手改拉速设定"}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE furnace_runs SET draw_speed_mm_min = ? WHERE id = ?",
            (draw_speed, run_id),
        )
        conn.commit()
        return {"ok": True, "run": get_run(run_id)}
    finally:
        conn.close()


def close_run_batch(run_id: int) -> dict[str, Any]:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE furnace_runs SET batch_status = 'closed', closed_at = ? WHERE id = ?",
            (_utc_now(), run_id),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def record_peak_temperature(run_id: int, peak: float) -> dict[str, Any]:
    if peak < MIN_FURNACE_CELSIUS:
        return {"ok": False, "reason": "炉温未达线禁开拉管机次", "peak": peak}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE furnace_runs SET actual_peak_celsius = ? WHERE id = ?",
            (peak, run_id),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def _next_run_code(conn) -> str:
    cur = conn.execute("SELECT COUNT(*) AS c FROM furnace_runs")
    n = int(cur.fetchone()["c"]) + 1
    return f"FR-{datetime.now().strftime('%Y%m%d')}-{n:04d}"


def _active_maint_for_lane(lane: str) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        return fetch_one(
            conn,
            "SELECT * FROM maint_plates WHERE furnace_lane = ? AND active = 1 LIMIT 1",
            (lane,),
        )
    finally:
        conn.close()


def dashboard_furnace_stats() -> dict[str, Any]:
    conn = get_connection()
    try:
        active = fetch_one(conn, "SELECT COUNT(*) AS c FROM furnace_runs WHERE batch_status = 'active'")
        closed = fetch_one(conn, "SELECT COUNT(*) AS c FROM furnace_runs WHERE batch_status = 'closed'")
        below = fetch_one(
            conn,
            "SELECT COUNT(*) AS c FROM furnace_runs WHERE actual_peak_celsius IS NOT NULL "
            "AND actual_peak_celsius < ?",
            (MIN_FURNACE_CELSIUS,),
        )
        return {
            "active_runs": active["c"] if active else 0,
            "closed_runs": closed["c"] if closed else 0,
            "below_line_runs": below["c"] if below else 0,
            "min_line_celsius": MIN_FURNACE_CELSIUS,
        }
    finally:
        conn.close()