#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""紫鸟 zn-open-eco 的 Amazon SP-API 代理薄封装,实现 base.Channel。

纪律:
- 只读方法(search/get/definition/preview)直接调;写方法(put/delete)必须显式 confirm=True,
  且 confirm 只能由 CLI 在人确认后传入(宪法闸口:花钱/物理世界动作人审)。
- 每次调用的请求+响应原样落 run_dir(付费查询必须留档);sellerId/店铺 ID 在留档里脱敏。
- 店铺按名字精确解析(zn-open-eco account stores),sellerId 从 store-auths 取,禁止手填。
- 调用前必须 `zn-open-eco capabilities --json` 可用;API Key 在 Keychain,不进仓。
"""
import json
import pathlib
import subprocess

from listing.channels.base import ChannelError, summarize_issues  # noqa: F401  summarize_issues 旧路径兼容
from listing.channels.spapi_common import DEFINITIONS, LISTINGS, SpApiBase  # noqa: F401

MODULE = "amazon-sp-api"
REGION_SITE = {"NA": "na", "EU": "eu", "FE": "fe"}


class ZiniaoError(ChannelError):
    pass


def _run(args, timeout=180):
    p = subprocess.run(["zn-open-eco", *args], capture_output=True, text=True, timeout=timeout)
    out = p.stdout.strip()
    if p.returncode != 0 and not out:
        raise ZiniaoError(f"zn-open-eco {' '.join(args[:2])} 失败: {p.stderr.strip()[:400]}")
    try:
        return json.loads(out) if out else {}
    except json.JSONDecodeError:
        raise ZiniaoError(f"zn-open-eco 返回非 JSON: {out[:300]} | stderr={p.stderr.strip()[:200]}")


def _unwrap(d):
    """紫鸟信封 {code,error_code,data} / {ret,status,data} → data;出错抛。"""
    if not isinstance(d, dict):
        return d
    if "error_code" in d and d.get("error_code") not in (0, None):
        raise ZiniaoError(f"紫鸟错误 error_code={d.get('error_code')}: {d.get('message')}")
    if d.get("ret") not in (None, 0):
        raise ZiniaoError(f"紫鸟错误 ret={d.get('ret')}: {d.get('msg')}")
    return d.get("data", d)


def resolve_store(store_name):
    """店铺名 → 店铺对象(精确同名唯一)。"""
    items = _unwrap(_run(["account", "stores"])) or []
    hit = [s for s in items if s.get("store_name") == store_name]
    if len(hit) != 1:
        names = [s.get("store_name") for s in items]
        raise ZiniaoError(f"店铺「{store_name}」精确匹配 {len(hit)} 条,可选={names}")
    return hit[0]


def store_auth(store_id):
    """店铺 → SP-API 授权记录(含 selling_partner_id 与 region);无授权抛。"""
    q = json.dumps({"account_id": int(store_id), "module": MODULE})
    d = _unwrap(_run(["dhttp", "GET", "/skills/store-auths", "--query", q]))
    items = (d or {}).get("items") or []
    items = [i for i in items if i.get("platform_type") == MODULE and i.get("auth_status") == 1]
    if not items:
        raise ZiniaoError(f"店铺 {store_id} 没有 amazon-sp-api 授权记录(需账号管理员在紫鸟 AI→设置→平台授权管理 授权)")
    return items[0]


class SpApi(SpApiBase):
    """一家店一个实例。run_dir 给了就逐次留档。凭证在 Keychain(zn-open-eco 自取),credentials 不用。"""
    name = "ziniao"
    tested = True

    def __init__(self, store_name, run_dir=None, _store=None, _auth=None, credentials=None):
        super().__init__(store_name, run_dir, credentials)
        st = _store or resolve_store(store_name)
        self.store_id = str(st["store_id"])
        au = _auth or store_auth(self.store_id)
        self.seller_id = au["selling_partner_id"]
        self.region = au.get("region") or "NA"
        self.site = REGION_SITE[self.region]
        self.run_dir = pathlib.Path(run_dir) if run_dir else None
        self._reset_archive()

    def _call(self, method, path, query=None, body=None, op="call", write=False, confirm=False):
        if write and not confirm:
            raise ZiniaoError(f"{op} 是写操作,未经人确认(confirm=False),拒发")
        args = ["http", method, f"/proxy/{self.site}{path}", "--module", MODULE,
                "--headers", json.dumps({"X-Account-Id": self.store_id})]
        if query:
            args += ["--query", json.dumps(query, ensure_ascii=False)]
        if body is not None:
            args += ["--body", json.dumps(body, ensure_ascii=False)]
        req = {"method": method, "path": path, "query": query, "body": body}
        try:
            resp = _run(args)
        except ZiniaoError as e:
            self._archive(op, req, {"error": str(e)})
            raise
        self._archive(op, req, resp)
        if isinstance(resp, dict) and resp.get("errors") and not resp.get("status"):
            raise ZiniaoError(f"SP-API {op} 错误: {json.dumps(resp['errors'], ensure_ascii=False)[:500]}")
        return resp
