# -*- coding: utf-8 -*-
"""通道适配器(零积分)。假通道跑完五阶段;写闸;旧路径兼容;工厂按店铺配置选通道。"""
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from listing.channels import ChannelError, open_channel  # noqa: E402
from listing.channels.base import Channel  # noqa: E402
from listing.channels.fake import FakeChannel  # noqa: E402
from listing.engine import batch  # noqa: E402

FIX = dict(json.loads((ROOT / "listing/fixtures/sample_input.json").read_text()), sku="US-SPR-50P-D999")
MK = "ATVPDKIKX0DER"



def test_every_channel_implements_the_interface():
    from listing.channels.flatfile import FlatfileChannel
    from listing.channels.spapi_direct import SpApiDirect
    from listing.channels.ziniao import SpApi
    need = {n for n, v in vars(Channel).items() if getattr(v, "__isabstractmethod__", False)}
    assert len(need) == 9
    for cls in (SpApi, FakeChannel, SpApiDirect, FlatfileChannel):
        assert not cls.__abstractmethods__, cls


def test_fake_write_gate():
    ch = FakeChannel()
    with pytest.raises(ChannelError):
        ch.put_listing("S", MK, {"attributes": {}})
    with pytest.raises(ChannelError):
        ch.delete_listing("S", MK)
    assert ch.count("putListingsItem") == 0


def test_factory_picks_channel(monkeypatch):
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    assert open_channel("任何店").name == "fake"
    monkeypatch.delenv("LISTING_CHANNEL")
    with pytest.raises(ChannelError):
        open_channel("x", store_cfg={"channel": "spapi_direct"})
    with pytest.raises(ChannelError):
        open_channel("x", store_cfg={"channel": "carrier_pigeon"})


def test_fetch_schema_through_fake(monkeypatch, tmp_path):
    from listing.producttype import fetch as f
    monkeypatch.setattr(f, "CACHE", tmp_path)
    meta = f.fetch(FakeChannel(), "SPRAY_BOTTLE", MK)
    assert (tmp_path / MK / "SPRAY_BOTTLE.json").stat().st_size > 1000 and meta["productType"] == "SPRAY_BOTTLE"


def test_five_stages_on_fake_channel(monkeypatch, tmp_path):
    """local → preview → put(--yes)→ readback → writeback(dry-run),全程假通道,零积分。"""
    state = tmp_path / "fake-state.json"
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    monkeypatch.setenv("LISTING_FAKE_STATE", str(state))
    b = tmp_path / "批次"
    b.mkdir()
    (b / f"{FIX['product_id']}.json").write_text(json.dumps(FIX, ensure_ascii=False))
    assert batch.main([str(b), "--stage", "local"]) == 0
    assert batch.main([str(b), "--stage", "preview"]) == 0
    assert batch.main([str(b), "--stage", "put", "--yes", "单测确认"]) == 0
    assert batch.main([str(b), "--stage", "readback"]) == 0          # 未到 not_before:跳过,不花钱
    assert json.loads((b / "状态.json").read_text())["items"][FIX["product_id"]]["state"] == "readback_pending"
    assert batch.main([str(b), "--stage", "readback", "--force-due"]) == 0
    assert batch.main([str(b), "--stage", "writeback", "--dry-run"]) == 0
    st = json.loads((b / "状态.json").read_text())["items"][FIX["product_id"]]
    assert st["put"]["status"] == "ACCEPTED" and st["put"]["confirm"] == "单测确认"
    assert st["readback"]["asin"].startswith("B0F") and st["readback"]["fnsku"]
    fake = json.loads(state.read_text())
    assert [c["op"] for c in fake["calls"]].count("putListingsItem") == 1
    assert [c["op"] for c in fake["calls"]].count("getListingsItem") == 1
    assert st["state"] == "live" and [h["state"] for h in st["history"]][-4:] == ["previewed", "submitted", "readback_pending", "live"]
