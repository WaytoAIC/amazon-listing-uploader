#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通道适配器接口:引擎只认这 9 个方法,不认识紫鸟。

纪律(不变量 §0):
- 写方法(put_listing / delete_listing)必须显式 confirm=True,否则抛 ChannelError,不发请求。
- 付费调用的请求+响应由各实现落 run_dir(sellerId/店铺 ID 脱敏、600)。
- 凭证只经 credentials 对象进来;紫鸟实现的凭证在 Keychain,由 zn-open-eco 自取,credentials 可为 None。
"""
import abc
import copy
import json
import os
import pathlib
import re
import time
import urllib.request


class ChannelError(RuntimeError):
    pass


class Channel(abc.ABC):
    """一家店一个实例。name 是通道名(stores.json 的 channel 字段)。"""
    name = "base"
    tested = False   # 真店铺跑通过才算;未实测的通道 put 前明确提示

    def __init__(self, store_name, run_dir=None, credentials=None):
        self.store_name = store_name
        self.run_dir = run_dir
        self.credentials = credentials

    # ---- 只读 ----
    @abc.abstractmethod
    def search_product_types(self, marketplace_id, item_name=None, keywords=None): ...

    @abc.abstractmethod
    def get_product_type_definition(self, product_type, marketplace_id, requirements="LISTING",
                                    enforced="ENFORCED", locale="en_US", seller_specific=True): ...

    @abc.abstractmethod
    def get_catalog_item(self, asin, marketplace_id, included_data="images,summaries,dimensions"): ...

    @abc.abstractmethod
    def preview_listing(self, sku, marketplace_id, body): ...

    @abc.abstractmethod
    def get_listing(self, sku, marketplace_id,
                    included_data="summaries,attributes,issues,offers,fulfillmentAvailability"): ...

    @abc.abstractmethod
    def get_inventory_summaries(self, sku, marketplace_id): ...

    # ---- 写(必须 confirm) ----
    @abc.abstractmethod
    def put_listing(self, sku, marketplace_id, body, confirm=False): ...

    @abc.abstractmethod
    def patch_listing(self, sku, marketplace_id, product_type, patches, confirm=False): ...

    @abc.abstractmethod
    def delete_listing(self, sku, marketplace_id, confirm=False): ...

    # ---- 通用 ----
    def for_run_dir(self, run_dir):
        """同一店铺的通道换个留档目录(每条品一个目录;并发时各数各的 NN- 序号,不抢号)。"""
        c = copy.copy(self)
        c.run_dir = pathlib.Path(run_dir) if run_dir else None
        c._reset_archive()
        return c

    def _reset_archive(self):
        self._n = 0
        if self.run_dir:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self._n = len([p for p in self.run_dir.iterdir() if re.match(r"^\d{2,}-", p.name)])

    def archive_count(self):
        return getattr(self, "_n", 0)

    def _archive_plain(self, op, req, resp):
        """无需脱敏的通道(假通道)用的留档,与紫鸟同一命名 NN-<op>.json。"""
        if not self.run_dir:
            return None
        self._n = getattr(self, "_n", 0) + 1
        fn = self.run_dir / f"{self._n:02d}-{op}.json"
        fn.write_text(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "store": self.store_name, "op": op,
                                  "request": req, "response": resp}, ensure_ascii=False, indent=1))
        os.chmod(fn, 0o600)
        return fn

    def download(self, url, timeout=120, retries=2):
        """schema 文件等公开资源下载;SSL 断流退避重试。"""
        last = None
        for i in range(retries + 1):
            try:
                return urllib.request.urlopen(url, timeout=timeout).read()
            except OSError as e:  # URLError/SSLError/超时都是 OSError
                last = e
                if i < retries:
                    time.sleep(2 ** (i + 1))
        raise ChannelError(f"下载失败({retries + 1} 次): {last}")


def summarize_issues(resp):
    """putListingsItem/getListingsItem 响应 → (status, [issue 摘要])。与通道无关。"""
    issues = resp.get("issues") or []
    out = []
    for i in issues:
        out.append({"severity": i.get("severity"), "code": i.get("code"),
                    "attrs": i.get("attributeNames") or [], "message": (i.get("message") or "")[:300],
                    "enforcements": i.get("enforcements")})
    return resp.get("status"), out
