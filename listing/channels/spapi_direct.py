#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直连 SP-API 通道:自建应用的 LWA 凭证,不经紫鸟、不花紫鸟积分。

⚠️ 未实测:只用模拟 HTTP 单测过,没碰过真 SP-API。
真用前先走一条 preview → 建可逆测试品 → 回读 → 删除,过了再把 tested 改 True。

凭证(永不进仓):$SPAPI_CREDENTIALS_FILE,缺省 ~/.config/listing/spapi.json:
  {"client_id": "...", "client_secret": "...",
   "stores": {"<店铺名>": {"refresh_token": "...", "seller_id": "...", "region": "na|eu|fe"}}}
只有一家店也可用环境变量:SPAPI_LWA_CLIENT_ID / SPAPI_LWA_CLIENT_SECRET / SPAPI_REFRESH_TOKEN / SPAPI_SELLER_ID / SPAPI_REGION。
"""
import json
import os
import pathlib
import time
import urllib.error
import urllib.parse
import urllib.request

from listing.channels.base import ChannelError
from listing.channels.spapi_common import SpApiBase

LWA_URL = "https://api.amazon.com/auth/o2/token"
ENDPOINT = {"na": "https://sellingpartnerapi-na.amazon.com", "eu": "https://sellingpartnerapi-eu.amazon.com",
            "fe": "https://sellingpartnerapi-fe.amazon.com"}
THROTTLE_RETRIES, TIMEOUT = 4, 60


def credentials_file():
    return pathlib.Path(os.environ.get("SPAPI_CREDENTIALS_FILE") or pathlib.Path.home() / ".config" / "listing" / "spapi.json")


def load_all():
    """→ {client_id, client_secret, stores:{名: {...}}}。没配 → None。"""
    f = credentials_file()
    if f.exists():
        d = json.loads(f.read_text())
        return d if d.get("client_id") and d.get("client_secret") else None
    e = os.environ
    if e.get("SPAPI_LWA_CLIENT_ID") and e.get("SPAPI_LWA_CLIENT_SECRET"):
        s = {"refresh_token": e.get("SPAPI_REFRESH_TOKEN"), "seller_id": e.get("SPAPI_SELLER_ID"),
             "region": e.get("SPAPI_REGION") or "na"}
        return {"client_id": e["SPAPI_LWA_CLIENT_ID"], "client_secret": e["SPAPI_LWA_CLIENT_SECRET"],
                "stores": {"*": s} if s["refresh_token"] and s["seller_id"] else {}}
    return None


def load_credentials(store_name):
    """店铺 → 这家店的完整凭证;环境变量那一组(键 *)对任何店名生效。没有 → None。"""
    d = load_all()
    s = (d or {}).get("stores", {})
    st = s.get(store_name) or s.get("*")
    if not st or not st.get("refresh_token") or not st.get("seller_id"):
        return None
    return {"client_id": d["client_id"], "client_secret": d["client_secret"], **st}


def fetch_token(cred):
    data = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": cred["refresh_token"],
                                   "client_id": cred["client_id"], "client_secret": cred["client_secret"]}).encode()
    req = urllib.request.Request(LWA_URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise ChannelError(f"LWA 换 token 失败 HTTP {e.code}(看 client_id/secret/refresh_token 是否对)") from None
    except OSError as e:
        raise ChannelError(f"LWA 换 token 网络错误: {e}") from None


class SpApiDirect(SpApiBase):
    name = "spapi_direct"
    tested = False

    def __init__(self, store_name, run_dir=None, credentials=None):
        super().__init__(store_name, run_dir, credentials)
        if not credentials:
            raise ChannelError(f"spapi_direct 没有店铺「{store_name}」的凭证(见 {credentials_file()}),"
                               "跑 python3 -m listing.cli detect 看可用通道")
        self.seller_id = credentials["seller_id"]
        self.region = (credentials.get("region") or "na").lower()
        if self.region not in ENDPOINT:
            raise ChannelError(f"未知区域 {self.region},可选 {list(ENDPOINT)}")
        self.run_dir = pathlib.Path(run_dir) if run_dir else None
        self._token = {}
        self._reset_archive()

    def _access_token(self):
        """token 存在共享 dict 里:for_run_dir 的副本共用,不每条品换一次。"""
        t = self._token
        if t.get("value") and time.time() < t["expires_at"] - 60:
            return t["value"]
        d = fetch_token(self.credentials)
        t.update(value=d["access_token"], expires_at=time.time() + int(d.get("expires_in", 3600)))
        return t["value"]

    def _send(self, method, url, body):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "x-amz-access-token": self._access_token(), "Content-Type": "application/json",
            "User-Agent": "amazon-listing-uploader/1.0 (Language=Python)"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return e.code, {"errors": [{"code": f"HTTP{e.code}", "message": raw.decode("utf-8", "replace")[:300]}]}

    def _call(self, method, path, query=None, body=None, op="call", write=False, confirm=False):
        if write and not confirm:
            raise ChannelError(f"{op} 是写操作,未经人确认(confirm=False),拒发")
        url = ENDPOINT[self.region] + urllib.parse.quote(path, safe="/-_.~")
        if query:
            url += "?" + urllib.parse.urlencode(query)
        req = {"method": method, "path": path, "query": query, "body": body}
        for i in range(THROTTLE_RETRIES + 1):   # 429=亚马逊没处理这次请求,写操作重发也安全;网络异常不重试,交引擎回读确认
            status, resp = self._send(method, url, body)
            if status != 429 or i == THROTTLE_RETRIES:
                break
            time.sleep(2 ** (i + 1))
        self._archive(op, req, resp)
        if status == 404 or (resp.get("errors") and not resp.get("status")):
            raise ChannelError(f"SP-API {op} 错误: HTTP {status} NOT_FOUND" if status == 404
                               else f"SP-API {op} 错误: HTTP {status} {json.dumps(resp.get('errors'), ensure_ascii=False)[:500]}")
        return resp
