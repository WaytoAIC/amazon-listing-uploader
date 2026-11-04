#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假通道:零积分跑通五阶段(单测 / 引擎断点续跑验收用),永不碰真店铺。

- 产品类型定义从本地 schema 缓存出(download 走 file://),目录数据从 catalog 参数出。
- 写方法同样要 confirm=True(闸与真通道一致)。
- state_file 给了就把店内 listing 与调用计数落盘:跨进程(杀进程再续跑)也能数清每个 SKU 被 PUT/预览了几次。
- slow 秒:每次调用前睡一下,给"中途杀进程"留窗口。
"""
import base64
import datetime
import hashlib
import json
import os
import pathlib
import threading
import time

from listing.channels.base import Channel, ChannelError

_LOCK = threading.Lock()

CACHE = pathlib.Path(__file__).resolve().parents[1] / "producttype" / "cache"
DEMO = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "schema"


class FakeChannel(Channel):
    name = "fake"
    tested = True

    def __init__(self, store_name="假店", run_dir=None, credentials=None, state_file=None, catalog=None,
                 preview_issues=None, slow=0.0, ready_after=0.0):
        super().__init__(store_name, run_dir, credentials)
        self.state_file = pathlib.Path(state_file) if state_file else None
        self.catalog = catalog or {}
        self.preview_issues = preview_issues or {}   # sku → [issue](如 8560)
        self.slow = slow
        self.ready_after = ready_after               # PUT 后多少秒才"落地" ASIN/FNSKU(模拟异步)
        self.state = {"listings": {}, "calls": []}
        if self.state_file and self.state_file.exists():
            self.state = json.loads(self.state_file.read_text())
        self.run_dir = pathlib.Path(run_dir) if run_dir else None
        self._reset_archive()

    def _mutate(self, fn):
        """落盘状态的读-改-写一律在锁里做(引擎并发 3 时各条的通道副本共用一个文件)。"""
        with _LOCK:
            if self.state_file and self.state_file.exists():   # 别的线程/进程可能写过
                self.state = json.loads(self.state_file.read_text())
            else:
                self.state = json.loads(json.dumps(self.state))
            fn(self.state)
            if self.state_file:
                tmp = self.state_file.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(self.state, ensure_ascii=False))
                tmp.replace(self.state_file)

    def _log(self, op, sku=None):
        if self.slow:
            time.sleep(self.slow)
        self._mutate(lambda s: s["calls"].append({"op": op, "sku": sku, "ts": time.time()}))

    def count(self, op, sku=None):
        return sum(1 for c in self.state["calls"] if c["op"] == op and (sku is None or c["sku"] == sku))

    # ---- 只读 ----
    def search_product_types(self, marketplace_id, item_name=None, keywords=None):
        self._log("searchDefinitionsProductTypes")
        names = sorted({p.stem for d in (CACHE, DEMO) for p in (d / marketplace_id).glob("*.json") if not p.name.endswith(".meta.json")})
        words = set((item_name or keywords or "").upper().split())
        hit = [n for n in names if set(n.split("_")) & words] or names[:1]
        return {"productTypes": [{"name": n, "displayName": n} for n in hit]}

    def search_catalog_items(self, marketplace_id, keywords, included_data=None, page_size=20):
        self._log("searchCatalogItems")
        return {"items": [dict(v, asin=k) for k, v in self.catalog.items()][:page_size]}

    def get_product_type_definition(self, product_type, marketplace_id, requirements="LISTING",
                                    enforced="ENFORCED", locale="en_US", seller_specific=True):
        self._log("getDefinitionsProductType")
        p = CACHE / marketplace_id / f"{product_type}.json"
        if not p.exists():      # 亚马逊 schema 不打包;试跑用 fixtures 里的合成 schema
            p = DEMO / marketplace_id / f"{product_type}.json"
        if not p.exists():
            raise ChannelError(f"假通道没有 {product_type} 的 schema")
        md5 = base64.b64encode(hashlib.md5(p.read_bytes()).digest()).decode()
        meta = CACHE / marketplace_id / f"{product_type}.meta.json"
        ver = json.loads(meta.read_text()).get("version") if meta.exists() else "fake"
        return {"schema": {"link": {"resource": p.as_uri()}, "checksum": md5},
                "productTypeVersion": {"version": ver, "latest": True}, "requirementsEnforced": enforced,
                "locale": locale, "propertyGroups": {}}

    def get_catalog_item(self, asin, marketplace_id, included_data="images,summaries,dimensions"):
        self._log(f"getCatalogItem-{asin}")
        if asin not in self.catalog:
            raise ChannelError(f"NOT_FOUND 假目录没有 {asin}")
        return self.catalog[asin]

    def preview_listing(self, sku, marketplace_id, body):
        self._log("putListingsItem-preview", sku)
        issues = self.preview_issues.get(sku) or []
        bad = any(i.get("severity") == "ERROR" for i in issues)
        resp = {"sku": sku, "status": "INVALID" if bad else "VALID", "issues": issues, "submissionId": "fake-preview"}
        self._archive_plain("putListingsItem-preview", {"sku": sku}, resp)
        if os.environ.get("LISTING_FAKE_DIE_AFTER_PREVIEW") == sku:   # 模拟"回执已落留档、状态没写"时被杀
            os._exit(9)
        return resp

    def get_listing(self, sku, marketplace_id,
                    included_data="summaries,attributes,issues,offers,fulfillmentAvailability"):
        self._log("getListingsItem", sku)
        rec = self.state["listings"].get(sku)
        if not rec:
            raise ChannelError(f"SP-API getListingsItem 错误: NOT_FOUND {sku}")
        if time.time() - rec["put_at"] < self.ready_after:
            return {"sku": sku, "summaries": [], "issues": [{"severity": "WARNING", "code": "100521",
                                                             "message": "审核中(假)"}]}
        tail = hashlib.md5(sku.encode()).hexdigest()[:8].upper()
        return {"sku": sku, "summaries": [{"asin": f"B0F{tail}", "status": ["DISCOVERABLE"], "fnSku": f"X0F{tail}",
                                           "productType": rec["productType"],
                                           "mainImage": {"link": "https://example.invalid/main.jpg"} if rec["image"] else None}],
                "issues": []}

    def get_inventory_summaries(self, sku, marketplace_id):
        self._log("getInventorySummaries", sku)
        rec = self.state["listings"].get(sku)
        if not rec or time.time() - rec["put_at"] < self.ready_after:
            return {"payload": {"inventorySummaries": []}}
        tail = hashlib.md5(sku.encode()).hexdigest()[:8].upper()
        return {"payload": {"inventorySummaries": [{"sellerSku": sku, "fnSku": f"X0F{tail}"}]}}

    # ---- 写 ----
    def put_listing(self, sku, marketplace_id, body, confirm=False):
        if not confirm:
            raise ChannelError("putListingsItem 是写操作,未经人确认(confirm=False),拒发")
        self._log("putListingsItem", sku)
        attrs = body.get("attributes") or {}
        rec = {"put_at": time.time(), "productType": body.get("productType"),
               "image": "main_product_image_locator" in attrs, "ts": datetime.datetime.now().isoformat(timespec="seconds")}
        self._mutate(lambda s: s["listings"].__setitem__(sku, rec))
        if os.environ.get("LISTING_FAKE_DIE_AFTER_PUT") == sku:   # 模拟"PUT 已发出、回执没记下"时进程被杀
            os._exit(9)
        resp = {"sku": sku, "status": "ACCEPTED", "submissionId": f"fake-{sku}", "issues": []}
        self._archive_plain("putListingsItem", {"sku": sku}, resp)
        return resp

    def patch_listing(self, sku, marketplace_id, product_type, patches, confirm=False):
        if not confirm:
            raise ChannelError("patchListingsItem 是写操作,未经人确认(confirm=False),拒发")
        self._log("patchListingsItem", sku)
        if sku not in self.state["listings"]:
            raise ChannelError(f"SP-API patchListingsItem 错误: NOT_FOUND {sku}")
        image = any("main_product_image_locator" in p["path"] for p in patches)
        self._mutate(lambda s: s["listings"][sku].__setitem__("image", s["listings"][sku]["image"] or image))
        return {"sku": sku, "status": "ACCEPTED", "submissionId": f"fake-patch-{sku}", "issues": []}

    def delete_listing(self, sku, marketplace_id, confirm=False):
        if not confirm:
            raise ChannelError("deleteListingsItem 是写操作,未经人确认(confirm=False),拒发")
        self._log("deleteListingsItem", sku)
        self._mutate(lambda s: s["listings"].pop(sku, None))
        return {"sku": sku, "status": "ACCEPTED", "submissionId": f"fake-del-{sku}", "issues": []}
