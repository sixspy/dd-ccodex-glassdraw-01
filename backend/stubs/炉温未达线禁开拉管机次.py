from __future__ import annotations

from typing import Any

from backend.config import FURNACE_MIN_CELSIUS

CUT_NAME = "炉温未达线禁开拉管机次"
PRIMARY_SCENE = "open_draw_run"
LINE_CELSIUS = FURNACE_MIN_CELSIUS


def evaluate(scene: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """切口：炉温未达线禁开拉管机次（真实强制在 furnace.service 同事务内）。"""
    if scene != PRIMARY_SCENE:
        return {"cut": CUT_NAME, "block": False, "skipped": True}
    block = _should_block(ctx)
    return {
        "cut": CUT_NAME,
        "block": block,
        "scene": scene,
        "message": "炉温未达线禁开拉管机次" if block else "放行",
        "stub": True,
    }


def _should_block(ctx: dict[str, Any]) -> bool:
    # 以炉线实测温度为准；缺实测时回退目标炉温（与开次写路径同口径）
    peak = ctx.get("actual_peak_celsius")
    if peak is None:
        peak = ctx.get("target_celsius", 0)
    try:
        v = float(peak)
    except (TypeError, ValueError):
        return False
    return v > 0 and v < LINE_CELSIUS
