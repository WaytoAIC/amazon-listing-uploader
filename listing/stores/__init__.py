#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""店铺能力模型:这家店能上什么——品牌、GTIN 豁免覆盖的产品类型、运费模板、发货渠道、通道。

local 阶段(零积分)先做 capability 校验,不满足的条目标 blocked 不进预览(11-03 两条 8560 白花积分的教训)。
- stores.json          人维护,可选(租户:config/tenants/<公司>/stores.json,--tenant 选;LISTING_CONFIG 换目录)
- stores_learned.json  机器写:预览 VALID → gtin_verified;预览 8560 → gtin_8560。8560 只说明没豁免,不说明有;
                       VALID 才算"已验证"。放行集合 = 人列的 ∪ 已验证。
- stores_detected.json 机器写:listing.cli detect 探到的通道(不进仓)。
三份都没有也能跑:配置说不了的项判 skip/warn(写明没校验什么),不拦;配置说得清的才 block。
"""
import datetime
import json
import os
import pathlib
import threading

from listing.core import sku as sku_rule
from listing.core.paths import CONFIG

_LOCK = threading.Lock()
PASS, WARN, SKIP, BLOCK = "pass", "warn", "skip", "block"


def _base(tenant=None):
    base = pathlib.Path(os.environ.get("LISTING_CONFIG") or CONFIG)
    return base / "tenants" / tenant if tenant else base


def _files(tenant=None):
    base = _base(tenant)
    return base / "stores.json", base / "stores_learned.json"


def detected_file(tenant=None):
    return _base(tenant) / "stores_detected.json"


def load(tenant=None):
    f, _ = _files(tenant)
    if not f.exists():
        return {}
    return {k: v for k, v in json.loads(f.read_text()).items() if not k.startswith("_")}


def store_cfg(name, tenant=None):
    d = load(tenant)
    if name not in d:
        raise KeyError(f"店铺「{name}」不在 {_files(tenant)[0]},可选 {list(d)}")
    return d[name]


def detected(name, tenant=None):
    f = detected_file(tenant)
    return ((json.loads(f.read_text()).get("stores") or {}).get(name) if f.exists() else None) or {}


def view(name, tenant=None):
    """这家店已知的一切:探测到的通道 + 人写的配置(人写的优先)。没配过 → 只有探测部分或空 dict。"""
    d = detected(name, tenant)
    base = {"best_channel": d["best"], "channels": d.get("channels"), "region": d.get("region")} if d.get("best") else {}
    return {**base, **(load(tenant).get(name) or {})}


def learned(name, tenant=None):
    _, f = _files(tenant)
    return (json.loads(f.read_text()).get(name) if f.exists() else None) or {}


def gtin_status(name, product_type, tenant=None):
    """→ exempt | not_exempt | unknown"""
    cfg, lr = view(name, tenant), learned(name, tenant)
    if product_type in (cfg.get("gtin_exempt_product_types") or []) or product_type in (lr.get("gtin_verified") or {}):
        return "exempt"
    if product_type in (lr.get("gtin_8560") or {}):
        return "not_exempt"
    return "unknown"


def _gtin_check(inp, name, cfg, tenant, probe_gtin):
    idn, pt = inp.get("identity", {}), inp["product_type"]
    if idn.get("external_id"):
        return PASS, f"带 {idn['external_id'].get('type')} 产品标识"
    if not idn.get("gtin_exemption"):
        return BLOCK, "没有 external_id 也没声明 GTIN 豁免 → 需 UPC/EAN"
    st = gtin_status(name, pt, tenant)
    if st == "exempt":
        return PASS, f"{pt} 在该店有豁免证据"
    lr = learned(name, tenant)
    if st == "not_exempt":
        ev = (lr.get("gtin_8560") or {}).get(pt, {}).get("evidence", "")
        return BLOCK, f"需豁免/UPC——品牌在 {pt} 下没有 GTIN 豁免(预览报过 8560:{ev})"
    if probe_gtin:
        return WARN, f"{pt} 豁免未知,--probe-gtin 放进预览试"
    if "gtin_exempt_product_types" not in cfg and not lr:
        return WARN, f"该店还没有任何豁免记录,放进预览试(VALID/8560 都会记下来,下次不再花)"
    return BLOCK, f"需豁免/UPC——{pt} 不在该店已验证豁免的产品类型里(人加进 stores.json,或 --probe-gtin 花 1 次预览试)"


def checks(inp, tenant=None, probe_gtin=False):
    """输入契约 → 逐项校验结果 [{check, verdict, reason}]。verdict=block 才拦;warn/skip 的 reason 写明没验什么。"""
    name = inp["store"]["name"]
    cfg = view(name, tenant)
    configured = name in load(tenant)
    idn, offer = inp.get("identity", {}), inp.get("offer", {})
    out = []

    def add(check, verdict, reason):
        out.append({"check": check, "verdict": verdict, "reason": reason})

    if not configured:
        add("store", WARN, f"店铺「{name}」没写 stores.json:品牌/发货/运费模板不校验,靠亚马逊预览把关")
    brands = [b for b in (cfg.get("brands") or [cfg.get("brand")]) if b]
    if not brands:
        add("brand", SKIP, "店铺没配备案品牌,未校验")
    elif idn.get("brand") in brands:
        add("brand", PASS, f"「{idn.get('brand')}」在备案品牌内")
    else:
        add("brand", BLOCK, f"品牌「{idn.get('brand')}」不在该店备案品牌 {brands}")
    add("gtin", *_gtin_check(inp, name, cfg, tenant, probe_gtin))
    mk = cfg.get("marketplace_id")
    if mk and inp["store"].get("marketplace_id") != mk:
        add("marketplace", BLOCK, f"站点 {inp['store'].get('marketplace_id')} 不是该店的 {mk}")
    images = inp.get("images") or {}
    if images.get("ai_temporary") and int(offer.get("quantity") or 0) > 0:
        add("image", BLOCK, "AI 临时图不得开售(库存>0),先换实拍图")
    elif not images.get("main"):
        add("image", WARN, "没有主图:建得出来但会被搜索压制(18320)")
    else:
        add("image", PASS, "AI 临时图(不得开售)" if images.get("ai_temporary") else "有主图")
    if offer.get("skip_offer"):
        add("offer", SKIP, "skip_offer:不建报价,发货/运费不校验")
    else:
        fc = offer.get("fulfillment_channel_code", "DEFAULT")
        if not cfg.get("fulfillment"):
            add("fulfillment", SKIP, "店铺没配发货渠道,未校验")
        elif fc in cfg["fulfillment"]:
            add("fulfillment", PASS, fc)
        else:
            add("fulfillment", BLOCK, f"发货渠道 {fc} 不在该店可用 {cfg['fulfillment']}")
        msg = offer.get("merchant_shipping_group")
        if msg and cfg.get("shipping_templates") and msg not in cfg["shipping_templates"]:
            add("shipping", BLOCK, f"运费模板 {msg} 不在该店 {list(cfg['shipping_templates'])}")
    bad = sku_rule.check(inp["sku"], cfg.get("sku_rule"))
    # 已建品(旧规则 SKU)还要能重预览/回读,这里只提示;真正拦在建品前(stage_put / run.py)
    add("sku", WARN if bad else PASS, f"{inp['sku']} {bad},建品时会被拒(店铺配置 sku_rule 可换规则)" if bad else inp["sku"])
    return out


def capability_issues(inp, tenant=None, probe_gtin=False):
    """输入契约 → 这家店做不到的地方(每条 = 拦住的理由)。空=放行。"""
    return [f"{c['check']}:{c['reason']}" for c in checks(inp, tenant, probe_gtin) if c["verdict"] == BLOCK]


def learn_from_preview(inp, status, issues, tenant=None):
    """预览结果 → 学豁免证据(只对"声明豁免且无 external_id"的条目)。返回学到的标签或 None。"""
    idn = inp.get("identity", {})
    if idn.get("external_id") or not idn.get("gtin_exemption"):
        return None
    codes = {str(i.get("code")) for i in issues or [] if i.get("severity") == "ERROR"}
    if "8560" in codes:
        key = "gtin_8560"
    elif status in ("VALID", "ACCEPTED") and not codes:
        key = "gtin_verified"
    else:
        return None
    name, pt = inp["store"]["name"], inp["product_type"]
    _, f = _files(tenant)
    with _LOCK:
        d = json.loads(f.read_text()) if f.exists() else {"_说明": "机器写:预览结果学到的店铺能力证据"}
        rec = d.setdefault(name, {}).setdefault(key, {})
        if pt not in rec:
            rec[pt] = {"evidence": f"{inp['product_id']} 预览 {'8560' if key == 'gtin_8560' else status}",
                       "date": datetime.date.today().isoformat(), "brand": idn.get("brand")}
            other = "gtin_verified" if key == "gtin_8560" else "gtin_8560"
            d[name].get(other, {}).pop(pt, None)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n")
    return key
