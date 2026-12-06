"""gd_f01 · 争用失败测（先红后绿）。

两个当班会话（op01 甲班 / qc02 乙班身份）同时提交开次：
- 冷炉（实测 120℃，机次号 glassdraw-01）：门槛先于写入，两个请求都必须被
  拒（400 炉温未达线），机次册与编年都不得多出 glassdraw-01；
- 热炉同号并发（1213℃，同一 run_code=glassdraw-01）：至多一个会话拿到
  机次号（200），另一个得到干净的 409 冲突，正式机次行与开次留痕各仅一行。

未修复实现的症状：并发下两个会话都可能拿到机次号（自动编号撞码时一个 200
一个未捕获 IntegrityError 的 500；串行化时则各插一行）。
"""
from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conftest import db_count, table_exists  # noqa: E402

CODE = "glassdraw-01"

COLD_BODY = {
    "run_code": CODE,
    "furnace_lane": "一号线",
    "target_celsius": 1210.0,
    "actual_peak_celsius": 120.0,
    "draw_speed_mm_min": 14.0,
    "notes": "race cold",
}

HOT_BODY = {
    "run_code": CODE,
    "furnace_lane": "一号线",
    "target_celsius": 1210.0,
    "actual_peak_celsius": 1213.0,
    "draw_speed_mm_min": 14.0,
    "notes": "race hot",
}

CREDENTIALS = (("op01", "op01"), ("qc02", "qc02"))


def _concurrent_open(app, body: dict[str, Any]) -> list[dict[str, Any]]:
    """两个线程各自登录、在栅栏处同时撞 POST /furnace/runs。"""
    barrier = threading.Barrier(2)
    outcomes: list[dict[str, Any]] = []
    outcomes_lock = threading.Lock()

    def worker(creds: tuple[str, str]) -> None:
        client = TestClient(app)
        login = client.post(
            "/api/v1/auth/login", json={"username": creds[0], "password": creds[1]}
        )
        assert login.status_code == 200, login.text
        token = login.json()["token"]
        barrier.wait(timeout=15)
        resp = client.post(
            "/api/v1/furnace/runs",
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {"raw": resp.text}
        with outcomes_lock:
            outcomes.append({"status": resp.status_code, "body": payload, "user": creds[0]})
        client.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(worker, creds) for creds in CREDENTIALS]
        for fut in futs:
            fut.result(timeout=60)
    return outcomes


def _trace_count(db_path: str, code: str) -> int | None:
    if not table_exists(db_path, "open_chronicle"):
        return None
    return db_count(
        db_path,
        "SELECT COUNT(*) FROM open_chronicle WHERE trace_code=? AND verdict='opened'",
        (code,),
    )


def test_race_cold_double_submit_both_blocked_no_new_number(gd_db, gd_app):
    outcomes = _concurrent_open(gd_app, dict(COLD_BODY))

    statuses = sorted(item["status"] for item in outcomes)
    assert statuses == [400, 400], f"冷炉双撞必须双双被门槛拒绝：{outcomes}"
    for item in outcomes:
        detail = item["body"].get("detail")
        assert "炉温未达线" in json.dumps(detail, ensure_ascii=False), item

    # 线外温度还挂在并发请求上：机次册不得多出 glassdraw-01 新号
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", (CODE,)) == 0
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs") == 2
    traces = _trace_count(gd_db, CODE)
    assert traces is not None and traces == 0


def test_race_hot_same_code_exactly_one_session_gets_number(gd_db, gd_app):
    outcomes = _concurrent_open(gd_app, dict(HOT_BODY))

    winners = [o for o in outcomes if o["status"] == 200]
    losers = [o for o in outcomes if o["status"] != 200]

    assert len(winners) == 1, f"同号并发必须只有一个会话拿到机次号：{outcomes}"
    winner_code = winners[0]["body"].get("run", {}).get("run_code")
    assert winner_code == CODE, f"胜者拿到的机次号应为 {CODE}，实际 {winner_code}"

    assert len(losers) == 1, outcomes
    assert losers[0]["status"] in (409, 400), f"败者应得到干净的冲突拒绝：{losers[0]}"

    # 正式机次行唯一
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", (CODE,)) == 1
    # 编年开次留痕也唯一（单写路径，不得草案/册各长一行）
    traces = _trace_count(gd_db, CODE)
    assert traces == 1, f"开次留痕应恰好一条：{traces}"
