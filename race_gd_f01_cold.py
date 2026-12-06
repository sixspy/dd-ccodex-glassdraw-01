#!/usr/bin/env python3
"""race_gd_f01_cold — gd_f01 冷炉并发双请求撞开次复现/验收脚本。

场景：炉线甲实测 120℃（线外），机次号 glassdraw-01。两个当班会话同时
POST /api/v1/furnace/runs。验收口径：
  * 两个请求都被「炉温未达线禁开拉管机次」拒绝（HTTP 400）；
  * 机次册 furnace_runs 中 glassdraw-01 零行、总机次数保持播种基线 2；
  * 编年 open_chronicle 中 glassdraw-01 的 opened 留痕零行；
  * 总览看板 /furnace/stats 的 active_runs 不增长。

用法：
    .venv/bin/python race_gd_f01_cold.py [port] [db_path]
退出码 0 = 冷炉并发下无新号（修复后）；1 = 仍有冷炉开次泄漏（修复前红）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 13419
DB_PATH = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("/tmp/gd_f01_race_cold.db")

if DB_PATH.exists():
    DB_PATH.unlink()
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
os.environ["GLASSDRAW_DB"] = str(DB_PATH)

sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from backend.db.connection import init_database  # noqa: E402
from backend.main import app  # noqa: E402

CODE = "glassdraw-01"
COLD_BODY = {
    "run_code": CODE,
    "furnace_lane": "一号线",
    "target_celsius": 1210.0,
    "actual_peak_celsius": 120.0,
    "draw_speed_mm_min": 14.0,
    "notes": "race_gd_f01_cold 并发撞开次",
}
SEED_RUN_COUNT = 2


def wait_health(base: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    last = None
    with httpx.Client(base_url=base, timeout=5.0) as client:
        while time.time() < deadline:
            try:
                resp = client.get("/api/health")
                if resp.status_code == 200:
                    return
                last = f"status={resp.status_code}"
            except Exception as exc:  # noqa: BLE001
                last = repr(exc)
            time.sleep(0.25)
    raise RuntimeError(f"服务未就绪：{last}")


def login(base: str, username: str, password: str) -> str:
    with httpx.Client(base_url=base, timeout=10.0) as client:
        resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
        resp.raise_for_status()
        return resp.json()["token"]


def main() -> int:
    init_database(force_seed=True)

    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, name="gd01-uvicorn", daemon=True)
    server_thread.start()

    base = f"http://127.0.0.1:{PORT}"
    try:
        wait_health(base)

        token_a = login(base, "op01", "op01")  # 拉管一线甲班
        token_b = login(base, "qc02", "qc02")  # 质检乙班
        print(f"[race] 两个当班身份已登录：op01 / qc02；冷炉实测 {COLD_BODY['actual_peak_celsius']}℃")

        barrier = threading.Barrier(2)
        outcomes: dict[str, dict] = {}
        lock = threading.Lock()

        def hit(name: str, token: str) -> None:
            with httpx.Client(base_url=base, timeout=15.0) as client:
                barrier.wait(timeout=15)
                resp = client.post(
                    "/api/v1/furnace/runs",
                    json=COLD_BODY,
                    headers={"Authorization": f"Bearer {token}"},
                )
                try:
                    body = resp.json()
                except Exception:  # noqa: BLE001
                    body = {"raw": resp.text}
                with lock:
                    outcomes[name] = {"status": resp.status_code, "body": body}

        threads = [
            threading.Thread(target=hit, args=("session-op01", token_a), name="race-a"),
            threading.Thread(target=hit, args=("session-qc02", token_b), name="race-b"),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        for name in ("session-op01", "session-qc02"):
            item = outcomes.get(name)
            print(f"[race] {name}: HTTP {item['status'] if item else 'NO_RESULT'} "
                  f"-> {json.dumps(item['body'], ensure_ascii=False)[:300] if item else ''}")

        con = sqlite3.connect(str(DB_PATH))
        try:
            reg_code = con.execute(
                "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", (CODE,)
            ).fetchone()[0]
            reg_total = con.execute("SELECT COUNT(*) FROM furnace_runs").fetchone()[0]
            has_chron = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='open_chronicle'"
            ).fetchone()
            chron_open = 0
            if has_chron:
                chron_open = con.execute(
                    "SELECT COUNT(*) FROM open_chronicle WHERE trace_code=? AND verdict='opened'",
                    (CODE,),
                ).fetchone()[0]
        finally:
            con.close()

        with httpx.Client(base_url=base, timeout=10.0) as client:
            stats = client.get(
                "/api/v1/furnace/stats", headers={"Authorization": f"Bearer {token_a}"}
            ).json()
        print(f"[race] 机次册 glassdraw-01 行数={reg_code}；机次册总行数={reg_total}；"
              f"编年 opened 留痕={chron_open}；看板 stats={json.dumps(stats, ensure_ascii=False)}")

        both_rejected = all(
            item and item["status"] == 400
            and "炉温未达线" in json.dumps(item["body"].get("detail"), ensure_ascii=False)
            for item in outcomes.values()
        )
        clean = (
            both_rejected
            and reg_code == 0
            and reg_total == SEED_RUN_COUNT
            and chron_open == 0
            and stats.get("active_runs") == 1
        )
        if clean:
            print("[race] PASS：线外温度挂在向导上时，双会话并发撞开次未多出任何新号。")
            return 0
        print("[race] RED/FAIL：冷炉并发下出现了开次泄漏（机次号或留痕/看板被污染）。")
        return 1
    finally:
        server.should_exit = True
        server_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
