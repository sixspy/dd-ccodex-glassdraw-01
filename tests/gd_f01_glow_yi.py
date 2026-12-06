"""gd_f01 · 乙写法失败测（先红后绿）。

乙层风险：把线外开次意图当成「影子草案」乐观推进，向导在冷炉（实测 120℃）
下仍把「确认开次」画成已成功（成功条 / 成功态按钮），而服务端其实拒绝。

本文件三层断言，全部针对「炉温开次向导」这一屏：
1. 第 4 步校验对实测 120℃ 必须 ok=False 且给出炉温未达线；
2. 向导提交所用的 POST /furnace/runs 在冷炉下必须 400、机次册零新增；
3. 前端向导源码必须把「实测炉温」接入第 4 步并随开次载荷上送；
4. Node harness 加载真实向导 JS（Vue 仅最小 shim）驱动渲染，断言冷炉下
   不调用 createRun、不画「已开立机次」、确认按钮仍是「确认开次」；
   热炉对照必须能画成功，证明 harness 不是空转。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conftest import auth_header, db_count, login_token  # noqa: E402

WIZARD_JS = ROOT / "frontend" / "js" / "views" / "furnace-wizard.js"
HARNESS_JS = Path(__file__).parent / "_harness" / "wizard_cold.js"
COLD_PAYLOAD = {
    "run_code": "glassdraw-01",
    "furnace_lane": "一号线",
    "target_celsius": 1210.0,
    "actual_peak_celsius": 120.0,
    "draw_speed_mm_min": 14.0,
}


def test_yi_step4_validation_flags_cold_peak(gd_client):
    token = login_token(gd_client)
    resp = gd_client.post(
        "/api/v1/furnace/wizard/validate",
        headers=auth_header(token),
        json={"step": 4, "run_id": None, "payload": dict(COLD_PAYLOAD)},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert any("炉温未达线" in issue for issue in body["issues"]), body


def test_yi_cold_create_is_rejected_at_server(gd_client, gd_db):
    """向导 submitRun 最终打的就是这个接口；冷炉必须被服务端拒绝。"""
    token = login_token(gd_client)
    resp = gd_client.post(
        "/api/v1/furnace/runs", headers=auth_header(token), json=dict(COLD_PAYLOAD)
    )
    assert resp.status_code == 400, f"向导冷炉提交竟成功：{resp.status_code} {resp.text}"
    assert "炉温未达线" in str(resp.json().get("detail"))
    assert db_count(gd_db, "SELECT COUNT(*) FROM furnace_runs WHERE run_code=?", ("glassdraw-01",)) == 0


def test_yi_wizard_source_binds_and_sends_measured_temperature():
    """向导第 4 步必须有实测炉温录入，并把它放进 createRun 载荷。"""
    src = WIZARD_JS.read_text(encoding="utf-8")

    # 第 4 步确认页要露出「实测炉温」控件（冷炉 120℃ 要能挂在向导上）
    assert "实测炉温" in src, "向导缺少实测炉温录入/展示，冷炉温度无处可填"
    assert '"data-testid": "actual-peak-input"' in src, "实测炉温控件缺少可测试锚点"

    # 定位 GlassApi.furnace.createRun({ ... }) 调用块，载荷必须含实测温度
    marker = "GlassApi.furnace.createRun({"
    start = src.find(marker)
    assert start != -1, "向导未调用 GlassApi.furnace.createRun"
    depth = 0
    end = None
    for i, ch in enumerate(src[start + len(marker) - 1 :], start=start + len(marker) - 1):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    assert end is not None, "createRun 载荷花括号未闭合"
    block = src[start:end]
    assert "actual_peak_celsius" in block, f"createRun 载荷未上送实测炉温：\n{block}"

    # 成功文案只能在 await 成功之后设置（不得在提交前乐观画成功）
    submit_start = src.find("async function submitRun")
    assert submit_start != -1
    submit_block = src[submit_start:src.find("async function ", submit_start + 10)]
    assert "await GlassApi.furnace.createRun" in submit_block
    success_pos = submit_block.find('已开立机次')
    await_pos = submit_block.find("await GlassApi.furnace.createRun")
    assert success_pos != -1 and await_pos != -1 and success_pos > await_pos


@pytest.mark.skipif(shutil.which("node") is None, reason="环境无 node，跳过真实向导渲染 harness")
def test_yi_node_harness_button_never_paints_success_on_cold():
    proc = subprocess.run(
        ["node", str(HARNESS_JS)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=90,
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("GD01_WIZARD_RESULT ")]
    assert lines, f"harness 未输出结果\nstdout={proc.stdout}\nstderr={proc.stderr}"
    result = json.loads(lines[-1].split(" ", 1)[1])
    assert not result.get("fatal"), result.get("fatal")

    cold = result["cold"]
    hot = result["hot"]
    assert cold["peakInputFound"] is True, cold
    assert cold["peakSetTo"] == 120
    assert cold["validateStep4Peak"] == 120
    assert cold["createCalls"] == 0, f"冷炉不得发出开次写请求：{cold}"
    assert cold["successPainted"] is False, f"向导把按钮/成功条画成已成功：{cold}"
    assert cold["issueShown"] is True, cold
    assert cold["confirmButtonPresent"] is True, cold
    assert cold["coldBlocked"] is True, cold

    # 热炉对照：同一 harness 必须能看到成功绘制，防止断言空转
    assert hot["peakInputFound"] is True
    assert hot["createCalls"] == 1 and hot["createPayloadHasPeak"] is True, hot
    assert hot["successPainted"] is True and hot["hotSucceeded"] is True, hot

    assert proc.returncode == 0, proc.stderr
