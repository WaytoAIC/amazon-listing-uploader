#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""能力探测:看这台机器上有什么通道、哪家店能走哪条,按优先级替店铺选好,用户不用手填 channel。

只读,不花紫鸟积分:只调 zn-open-eco 的 capabilities / account / dhttp(紫鸟只对 http 代理调用扣积分,),
直连只看凭证配了没有(--verify 才换一次 LWA token,亚马逊不收费)。
结果写 config/stores_detected.json(gitignore:店铺清单不进仓;只存店名/区域/通道,不存 sellerId 与店铺 ID)。

优先级 PRIORITY:紫鸟(已实测)> 直连(未实测,跑通后再提到前面)> xlsx 人传(兜底)。假通道只显式选(--channel fake),永不自动选。
用法: python3 -m listing.cli detect [--verify] [--json] [--no-write] [--tenant X]
"""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys

from listing.channels.base import ChannelError

PRIORITY = ["ziniao", "spapi_direct", "flatfile"]
FALLBACK = "flatfile"
ZN_TIMEOUT = 60


def _zn(args):
    from listing.channels import ziniao
    return ziniao._unwrap(ziniao._run(args, timeout=ZN_TIMEOUT))


def probe_ziniao():
    """→ {available, tested, note, stores:{店名: 区域}}。缺 CLI/没登录/没授权都是"不可用",不抛。"""
    out = {"available": False, "tested": True, "note": "", "stores": {}, "unauthorized": 0}
    if not shutil.which("zn-open-eco"):
        out["note"] = "没装 zn-open-eco"
        return out
    from listing.channels import ziniao
    try:
        p = subprocess.run(["zn-open-eco", "capabilities", "--json"], capture_output=True, text=True, timeout=ZN_TIMEOUT)
        cap = json.loads(p.stdout or "{}")
        if not cap.get("remote_api"):
            out["note"] = "zn-open-eco 没有远程 API 能力(未登录?)"
            return out
        for s in _zn(["account", "stores"]) or []:
            q = json.dumps({"account_id": int(s["store_id"]), "module": ziniao.MODULE})
            items = (_zn(["dhttp", "GET", "/skills/store-auths", "--query", q]) or {}).get("items") or []
            hit = [i for i in items if i.get("platform_type") == ziniao.MODULE and i.get("auth_status") == 1]
            if hit:
                out["stores"][s["store_name"]] = hit[0].get("region") or "NA"
            else:
                out["unauthorized"] += 1
    except (ChannelError, ValueError, OSError, subprocess.SubprocessError) as e:
        out["note"] = f"探测失败: {str(e)[:200]}"
        return out
    out["available"] = bool(out["stores"])
    out["note"] = f"{len(out['stores'])} 家店有 amazon-sp-api 授权" + (f",另 {out['unauthorized']} 家没有" if out["unauthorized"] else "") \
        if out["stores"] else "紫鸟里没有店铺授权 amazon-sp-api"
    return out


def probe_spapi_direct(verify=False):
    from listing.channels import spapi_direct as d
    out = {"available": False, "tested": False, "note": "", "stores": {}}
    try:
        cred = d.load_all()
    except (ValueError, OSError) as e:
        out["note"] = f"凭证文件读不了: {e}"
        return out
    if not cred:
        out["note"] = f"没配凭证({d.credentials_file()} 或 SPAPI_* 环境变量)"
        return out
    stores = {k: (v.get("region") or "na").upper() for k, v in (cred.get("stores") or {}).items()
              if v.get("refresh_token") and v.get("seller_id")}
    if not stores:
        out["note"] = "有 LWA 应用凭证,但没有店铺的 refresh_token + seller_id"
        return out
    out.update(stores=stores, available=True, note=f"{len(stores)} 家店配了凭证(未实测)")
    if verify:
        first = next(iter(stores))
        try:
            d.fetch_token(d.load_credentials(first))
            out["note"] = f"{len(stores)} 家店配了凭证,LWA 换 token 通过(未实测建品)"
        except ChannelError as e:
            out.update(available=False, note=str(e)[:200])
    return out


def probe_flatfile():
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        return {"available": False, "tested": True, "note": "缺 openpyxl(pip install openpyxl)", "stores": {}}
    return {"available": True, "tested": True, "note": "任何店都能用:导出 xlsx,人工到后台上传", "stores": {}}


def probe_all(verify=False):
    return {"ziniao": probe_ziniao(), "spapi_direct": probe_spapi_direct(verify), "flatfile": probe_flatfile(),
            "fake": {"available": True, "tested": True, "note": "只试跑,不碰真店铺;--channel fake 显式选", "stores": {}}}


def store_channels(probes, store):
    """这家店能走的通道,按优先级。"""
    out = []
    for name in PRIORITY:
        p = probes[name]
        if p["available"] and (name == FALLBACK or store in p["stores"] or "*" in p["stores"]):
            out.append(name)
    return out


def summarize(probes):
    """→ {店名: {channels, best, region}};只列探测到的店。"""
    names = sorted({s for p in probes.values() for s in p["stores"] if s != "*"})
    res = {}
    for s in names:
        ch = store_channels(probes, s)
        region = probes["ziniao"]["stores"].get(s) or probes["spapi_direct"]["stores"].get(s)
        res[s] = {"channels": ch, "best": ch[0] if ch else None, "region": region}
    return res


def save(stores_found, tenant=None):
    from listing import stores
    f = stores.detected_file(tenant)
    d = {"_说明": "机器写(listing.cli detect):店铺能走哪些通道。不进仓,可删,删了下次自动重探。",
         "at": datetime.date.today().isoformat(), "stores": stores_found}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n")
    os.chmod(f, 0o600)
    return f


def best_for(store, tenant=None):
    """没有探测记录时现探一次(零积分):→ (通道, 原因)。这家店走不了 API 就落到 xlsx。"""
    probes = probe_all()
    found = summarize(probes)
    save(found, tenant)
    ch = store_channels(probes, store)
    if ch and ch[0] != FALLBACK:
        return ch[0], "现场探测"
    why = "; ".join(f"{n}: {probes[n]['note']}" for n in PRIORITY[:-1])
    return (FALLBACK, f"店铺「{store}」没有可用 API 通道,落到 xlsx 人传({why})") if ch else (None, why)


def render(probes, found):
    label = {"ziniao": "紫鸟 SP-API 代理", "spapi_direct": "直连 SP-API", "flatfile": "类目模板 xlsx", "fake": "假通道"}
    lines = ["探测只用免费接口,不花紫鸟积分。", ""]
    for i, n in enumerate(PRIORITY + ["fake"], 1):
        p = probes[n]
        rank = "试跑" if n == "fake" else f"优先级 {i}"
        lines.append(f"{'✅' if p['available'] else '✗ '} {label[n]:<16} {n:<13} {rank:<6} "
                     f"{'' if p['tested'] else '[未实测] '}{p['note']}")
    lines.append("")
    if found:
        lines.append("店铺 → 自动选用:")
        lines += [f"  {s}({v['region']}): {v['best']}  可用 {v['channels']}" for s, v in found.items()]
    else:
        lines.append(f"没探测到 API 店铺:任何店都走 {FALLBACK}(导出 xlsx 人传)。")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify", action="store_true", help="直连:实际换一次 LWA token")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-write", action="store_true", help="只看,不写探测记录")
    ap.add_argument("--tenant")
    a = ap.parse_args(argv)
    probes = probe_all(a.verify)
    found = summarize(probes)
    if not a.no_write:
        save(found, a.tenant)
    print(json.dumps({"channels": probes, "stores": found}, ensure_ascii=False, indent=1) if a.json else render(probes, found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
