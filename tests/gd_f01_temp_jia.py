"""gd_f01 · 甲写法失败测（先红后绿）。

主链路：「炉温未达线禁开拉管机次」。
甲口径：达线门槛与开次落库（正式机次行 + 编年开次留痕）收在同一写事务里；
门槛未过则整段不写，正式机次册零新增、编年无开次行、总览看板机次数不变。

冷炉夹具：炉线「一号线」实测 120℃，机次号 glassdraw-01。
当前（未修复）实现的症状：炉温机次服务在线外温度下仍插入了机次，
向导弹开次成功、编年/机次册多出一行、看板在运机次 +1。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.furnace import service as furnace_svc  # noqa: E402
from conftest import auth_header, db_count, login_token, table_exists  # noqa: E402

COLD_CODE = "glassdraw-01"
COLD_TEMP = 120.0
LINE = furnace_svc.MIN_FURNACE_CELSIUS

COLD_PAYLOAD = {
    "run_code": COLD_CODE,
    "furnace_lane": "一号线",
    "target_celsius": 1210.0,
    "actual_peak_celsius": COLD_TEMP,
    "draw_speed_mm_min": 14.0,
    "notes": "夜班冷炉复现：炉线甲实测120度",
}

SEED_RUN_COUNT = 2  # fixtures/seed.json 自带 FR-20260403-0001(active) 与 FR-20260402-0099(closed)


def _open_trace_count(db_path: str, code: str) -> int | None:
    if not table_exists(db_path, "open_chronicle"):
        return None
    return db_count(
        db_path,
        "SELECT COUNT(*) FROM open_chronicle WHERE trace_code=? AND verdict='opened'",
        (code,),
    )


def test_line_threshold_is_1180_and_cold_is_off_line():
    assert LINE >= 1000.0  # 玻璃拉管炉温量级
    assert COLD_TEMP < LINE


def test_jia_service_cold_open_rejected_and_register_unchanged(gd_db):
    """失败测甲核心：线外温度下，炉温机次服务不得插入机次。"""
    result = furnace_svc.create_run_draft(dict(COLD_PAYLOAD), operator_id=1)

    # 门槛未过：必须返回失败且原因指向炉温线
    assert result.get("ok") is False, f"冷炉开次竟被放行：{result}"
    assert "炉温未达线" in str(result.get("reason", "")), result

    # 正式机次册：glassdraw-01 零行，种子两行零改
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", (COLD_CODE,)) == 0
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs") == SEED_RUN_COUNT

    # 编年审计：不得留下 glassdraw-01 的开次留痕
    traces = _open_trace_count(gd_db, COLD_CODE)
    assert traces is not None, "缺少编年审计表 open_chronicle（开次留痕服务未落地）"
    assert traces == 0


def test_jia_dashboard_run_count_does_not_grow_on_cold(gd_db):
    """总览看板的机次数来自机次册：冷炉尝试后在运机次不得 +1。"""
    before = furnace_svc.dashboard_furnace_stats()
    assert before["active_runs"] == 1  # 种子仅 FR-20260403-0001 active

    result = furnace_svc.create_run_draft(dict(COLD_PAYLOAD), operator_id=1)
    assert result.get("ok") is False

    after = furnace_svc.dashboard_furnace_stats()
    assert after["active_runs"] == 1, f"冷炉假绿污染看板：{after}"
    assert after["below_line_runs"] == 0  # 冷行根本没入库，不应计入未达线


def test_jia_api_cold_open_returns_400_and_dashboard_stays(gd_client, gd_db):
    """HTTP 主链路（向导实际调用的 POST /api/v1/furnace/runs）同样必须拦截。"""
    token = login_token(gd_client, "op01", "op01")
    resp = gd_client.post(
        "/api/v1/furnace/runs", headers=auth_header(token), json=dict(COLD_PAYLOAD)
    )
    assert resp.status_code == 400, f"冷炉开次 HTTP 竟成功：{resp.status_code} {resp.text}"
    detail = resp.json().get("detail")
    assert "炉温未达线" in str(detail), detail

    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", (COLD_CODE,)) == 0

    stats = gd_client.get("/api/v1/furnace/stats", headers=auth_header(token)).json()
    assert stats["active_runs"] == 1


def test_jia_hot_open_uses_single_write_path_with_chronicle(gd_db):
    """对照（热炉达线）：同一条写路径应落正式机次行 + 一条编年开次留痕。"""
    hot = dict(COLD_PAYLOAD)
    hot["run_code"] = "glassdraw-hot-01"
    hot["actual_peak_celsius"] = 1213.5

    result = furnace_svc.create_run_draft(hot, operator_id=1)
    assert result.get("ok") is True, result
    run = result["run"]
    assert run["run_code"] == "glassdraw-hot-01"
    assert float(run["actual_peak_celsius"]) == 1213.5
    assert run["batch_status"] == "active"

    traces = _open_trace_count(gd_db, "glassdraw-hot-01")
    assert traces == 1, f"达线开次应有且仅有一条编年留痕，实际 {traces}"
