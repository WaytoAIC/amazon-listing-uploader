# -*- coding: utf-8 -*-
"""通道工厂:店铺 → 通道实例。引擎只调 open_channel,通道不用人手选:
选择顺序 = 显式指定(--channel / LISTING_CHANNEL)> 店铺配置 channel > 探测记录 > 现场探测 > xlsx 兜底(detect.py)。

LISTING_CHANNEL=fake 环境变量强制走假通道(单测 / 续跑验收;假通道永不碰真店铺),
LISTING_FAKE_STATE 指定假通道的落盘文件(跨进程计数),LISTING_FAKE_SLOW 每次调用前睡几秒。
"""
import os

from listing.channels.base import Channel, ChannelError, summarize_issues  # noqa: F401

OFFLINE = {"flatfile"}   # 没有接口的通道:引擎不拉 schema、不预览、不回读


def resolve_kind(store_name, store_cfg=None, tenant=None, channel=None):
    """→ (通道名, 怎么选到的)。"""
    from listing import stores
    from listing.channels import detect
    forced = channel or os.environ.get("LISTING_CHANNEL")
    if forced:
        return forced, "显式指定"
    cfg = store_cfg if store_cfg is not None else stores.view(store_name, tenant)
    if cfg.get("channel"):
        return cfg["channel"], "店铺配置"
    if cfg.get("best_channel"):
        return cfg["best_channel"], "探测记录"
    kind, why = detect.best_for(store_name, tenant)
    if not kind:
        raise ChannelError(f"店铺「{store_name}」没有任何可用通道:{why}")
    return kind, why


def open_channel(store_name, run_dir=None, credentials=None, store_cfg=None, tenant=None, channel=None):
    from listing import stores
    cfg = store_cfg if store_cfg is not None else stores.view(store_name, tenant)
    kind, _ = resolve_kind(store_name, cfg, tenant, channel)
    ref = cfg.get("store_ref") or store_name
    if kind == "fake":
        from listing.channels.fake import FakeChannel
        return FakeChannel(store_name, run_dir, credentials, state_file=os.environ.get("LISTING_FAKE_STATE"),
                           slow=float(os.environ.get("LISTING_FAKE_SLOW") or 0))
    if kind == "ziniao":
        from listing.channels.ziniao import SpApi
        return SpApi(ref, run_dir=run_dir, credentials=credentials)
    if kind == "spapi_direct":
        from listing.channels.spapi_direct import SpApiDirect, load_credentials
        return SpApiDirect(ref, run_dir, credentials or load_credentials(ref))
    if kind == "flatfile":
        from listing.channels.flatfile import FlatfileChannel
        return FlatfileChannel(store_name, run_dir, credentials)
    raise ChannelError(f"未知通道 {kind}(店铺 {store_name})")
