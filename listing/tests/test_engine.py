# -*- coding: utf-8 -*-
"""执行引擎(零积分,假通道)。状态机、断点续跑不重复花钱不重复 PUT、预算闸、并发与缓存、旧状态迁移。"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from listing.engine import batch as eng  # noqa: E402

FIX = json.loads((ROOT / "listing/fixtures/sample_input.json").read_text())
PIDS = [f"ITEM-T{i:03d}" for i in range(1, 5)]


def _batch(tmp_path):
    b = tmp_path / "批次"
    b.mkdir()
    for i, pid in enumerate(PIDS):
        (b / f"{pid}.json").write_text(json.dumps(dict(FIX, product_id=pid, sku=f"US-SPR-50P-T{i:03d}"), ensure_ascii=False))
    return b


def _run(b, state, *args, env=None, timeout=60):
    e = dict(os.environ, LISTING_CHANNEL="fake", LISTING_FAKE_STATE=str(state), **(env or {}))
    return subprocess.run([sys.executable, "-m", "listing.engine.batch", str(b), *args], cwd=ROOT, env=e,
                          capture_output=True, text=True, timeout=timeout)


def _counts(state, op):
    calls = json.loads(state.read_text())["calls"]
    out = {}
    for c in calls:
        if c["op"] == op:
            out[c["sku"]] = out.get(c["sku"], 0) + 1
    return out


def _states(b):
    return {p: r["state"] for p, r in json.loads((b / "状态.json").read_text())["items"].items()}


def test_killed_after_put_sent_resume_never_reputs(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    r = _run(b, state, "--resume", "--until", "put", "--yes", "单测确认", env={"LISTING_FAKE_DIE_AFTER_PUT": "US-SPR-50P-T001"})
    assert r.returncode == 9, r.stdout + r.stderr          # 第 2 条 PUT 发出后进程死了
    assert json.loads((b / "状态.json").read_text())["items"][PIDS[1]].get("inflight", {}).get("stage") == "put"
    r = _run(b, state, "--resume", "--until", "put", "--yes", "单测确认")
    assert r.returncode == 0, r.stdout + r.stderr
    rec = json.loads((b / "状态.json").read_text())["items"][PIDS[1]]
    assert any("上次 PUT 中断" in (h.get("note") or "") for h in rec["history"])
    assert _counts(state, "putListingsItem") == {f"US-SPR-50P-T{i:03d}": 1 for i in range(4)}
    assert _counts(state, "putListingsItem-preview") == {f"US-SPR-50P-T{i:03d}": 1 for i in range(4)}
    assert set(_states(b).values()) == {"readback_pending"}
    r = _run(b, state, "--resume", "--until", "readback", "--force-due")
    assert set(_states(b).values()) == {"live"} and _counts(state, "putListingsItem")["US-SPR-50P-T001"] == 1


def test_killed_after_preview_receipt_recovered_from_archive(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    r = _run(b, state, "--resume", "--workers", "1", env={"LISTING_FAKE_DIE_AFTER_PREVIEW": "US-SPR-50P-T002"})
    assert r.returncode == 9
    r = _run(b, state, "--resume")
    assert r.returncode == 0 and "从中断恢复(preview)" in r.stdout, r.stdout
    assert _counts(state, "putListingsItem-preview") == {f"US-SPR-50P-T{i:03d}": 1 for i in range(4)}   # 回执从留档捡回,不重花
    assert set(_states(b).values()) == {"previewed"}


def test_random_sigkill_then_resume(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    e = dict(os.environ, LISTING_CHANNEL="fake", LISTING_FAKE_STATE=str(state), LISTING_FAKE_SLOW="0.4")
    p = subprocess.Popen([sys.executable, "-m", "listing.engine.batch", str(b), "--resume", "--until", "put", "--yes", "确认"],
                         cwd=ROOT, env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2.2)
    p.send_signal(signal.SIGKILL)
    p.wait()
    for _ in range(3):   # 续跑 → 回读确认结果未知的 PUT → 没落地的才再 PUT(带确认)
        _run(b, state, "--resume", "--until", "put", "--yes", "确认")
        _run(b, state, "--resume", "--until", "readback", "--force-due")
        if set(_states(b).values()) == {"live"}:
            break
    puts, prev = _counts(state, "putListingsItem"), _counts(state, "putListingsItem-preview")
    assert set(_states(b).values()) == {"live"}, _states(b)
    assert puts == {f"US-SPR-50P-T{i:03d}": 1 for i in range(4)}, puts        # 不重复 PUT
    assert all(v == 1 for v in prev.values()) and len(prev) == 4, prev  # 不重复花预览


def test_preview_skipped_when_same_payload_already_previewed(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    _run(b, state, "--resume")
    r = _run(b, state, "--stage", "preview", "--include-failed")
    assert "不重花" in r.stdout or "没有处在入口状态" in r.stdout
    assert all(v == 1 for v in _counts(state, "putListingsItem-preview").values())


def test_budget_gate_refuses(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    assert _run(b, state, "--stage", "local").returncode == 0
    r = _run(b, state, "--stage", "preview", "--budget", "3")
    assert r.returncode == 3 and "超预算" in r.stderr
    assert not state.exists() or not _counts(state, "putListingsItem-preview")


def test_put_requires_confirmation_and_logs_it_append_only(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    _run(b, state, "--resume")
    assert _run(b, state, "--stage", "put").returncode == 2
    assert not (b / "confirm-put.txt").exists()
    _run(b, state, "--stage", "put", "--yes", "第一次确认", "--only", PIDS[0])
    _run(b, state, "--stage", "put", "--yes", "第二次确认")
    txt = (b / "confirm-put.txt").read_text()
    assert "第一次确认" in txt and "第二次确认" in txt


def test_readback_respects_not_before(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    _run(b, state, "--resume", "--until", "put", "--yes", "确认")
    r = _run(b, state, "--stage", "readback")
    assert "未到回读时间" in r.stdout and not _counts(state, "getListingsItem")


def test_derives_state_from_old_status_records():
    """旧 状态.json(无 state 字段)的推导;用固定样本,不读会继续推进的真实批次。"""
    ok = {"ok": True}
    assert eng.derive_state({"readback": ok, "put": ok}, True) == "live"
    assert eng.derive_state({"put": ok, "preview": ok}, True) == "readback_pending"
    assert eng.derive_state({"preview": ok, "local": ok}, True) == "previewed"
    assert eng.derive_state({"preview": {"ok": False, "issues": [{"code": "8560"}]}}, True) == "blocked"



def test_inflight_put_that_never_landed_goes_back_to_previewed(tmp_path):
    b, state = _batch(tmp_path), tmp_path / "fake.json"
    _run(b, state, "--resume")                      # 全部 previewed
    st = json.loads((b / "状态.json").read_text())
    st["items"][PIDS[0]]["inflight"] = {"stage": "put", "op": "putListingsItem", "n": 1, "confirm": "x", "ts": "t"}
    (b / "状态.json").write_text(json.dumps(st, ensure_ascii=False))   # 伪造"PUT 前被杀":没发出、没回执
    _run(b, state, "--stage", "report")
    assert _states(b)[PIDS[0]] == "readback_pending"
    _run(b, state, "--stage", "readback", "--force-due")
    assert _states(b)[PIDS[0]] == "previewed"       # 回读确认没落地 → 可再 PUT
    _run(b, state, "--stage", "put", "--yes", "确认", "--only", PIDS[0])
    assert _counts(state, "putListingsItem") == {"US-SPR-50P-T000": 1}



def test_ai_temporary_image_blocks_stock():
    from listing import stores
    d = dict(FIX, images={"main": "https://x/a.jpg", "ai_temporary": True}, offer={"skip_offer": False, "price": 9.0, "quantity": 5})
    assert any(x.startswith("image:") for x in stores.capability_issues(d))

