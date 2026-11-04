#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SP-API 的 9 个业务方法(紫鸟代理与直连共用):路径/查询参数只写这一份,两边只差 _call 怎么发。

留档同一格式:runs/…/NN-<op>.json,sellerId/店铺 ID 脱敏、600。
"""
import datetime
import json
import os

from listing.channels.base import Channel

LISTINGS = "/listings/2021-08-01/items"
DEFINITIONS = "/definitions/2020-09-01/productTypes"


class SpApiBase(Channel):
    seller_id = ""
    store_id = ""

    def _call(self, method, path, query=None, body=None, op="call", write=False, confirm=False):
        raise NotImplementedError

    def _redact(self, text):
        for secret, mask in ((self.seller_id, "<sellerId>"), (self.store_id, "<storeId>")):
            if secret:
                text = text.replace(secret, mask)
        return text

    def _archive(self, op, req, resp):
        if not self.run_dir:
            return None
        self._n += 1
        fn = self.run_dir / f"{self._n:02d}-{op}.json"
        rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "store": self.store_name,
               "op": op, "request": req, "response": resp}
        fn.write_text(self._redact(json.dumps(rec, ensure_ascii=False, indent=1)))
        os.chmod(fn, 0o600)
        return fn

    # ---- 只读 ----
    def search_product_types(self, marketplace_id, item_name=None, keywords=None):
        q = {"marketplaceIds": marketplace_id}
        if item_name:
            q["itemName"] = item_name
            q["searchLocale"] = "en_US"
        elif keywords:
            q["keywords"] = keywords
        return self._call("GET", DEFINITIONS, q, op="searchDefinitionsProductTypes")

    def get_product_type_definition(self, product_type, marketplace_id, requirements="LISTING",
                                    enforced="ENFORCED", locale="en_US", seller_specific=True):
        q = {"marketplaceIds": marketplace_id, "requirements": requirements,
             "requirementsEnforced": enforced, "locale": locale}
        if seller_specific:
            q["sellerId"] = self.seller_id
        return self._call("GET", f"{DEFINITIONS}/{product_type}", q, op="getDefinitionsProductType")

    def get_listing(self, sku, marketplace_id,
                    included_data="summaries,attributes,issues,offers,fulfillmentAvailability"):
        q = {"marketplaceIds": marketplace_id, "includedData": included_data, "issueLocale": "en_US"}
        return self._call("GET", f"{LISTINGS}/{self.seller_id}/{sku}", q, op="getListingsItem")

    def get_catalog_item(self, asin, marketplace_id, included_data="images,summaries,dimensions"):
        """Catalog Items 2022-04-01:取 ASIN 目录数据(图/尺寸/摘要)。只读,紫鸟通道花积分 1 次。"""
        q = {"marketplaceIds": marketplace_id, "includedData": included_data}
        return self._call("GET", f"/catalog/2022-04-01/items/{asin}", q, op=f"getCatalogItem-{asin}")

    def search_catalog_items(self, marketplace_id, keywords, included_data="summaries,productTypes,classifications,salesRanks",
                             page_size=20):
        """Catalog Items 2022-04-01:按词搜同类品,一次带回类型/类目/排名。只读,紫鸟通道花积分 1 次。"""
        q = {"marketplaceIds": marketplace_id, "keywords": keywords.replace(",", " "),
             "includedData": included_data, "pageSize": page_size}
        return self._call("GET", "/catalog/2022-04-01/items", q, op="searchCatalogItems")

    def get_inventory_summaries(self, sku, marketplace_id):
        """FBA Inventory v1:取 SKU 的 FNSKU/库存摘要(建品后异步约 2h 才有)。只读,紫鸟通道花积分 1 次。"""
        q = {"granularityType": "Marketplace", "granularityId": marketplace_id, "marketplaceIds": marketplace_id,
             "sellerSkus": sku, "details": "true"}
        return self._call("GET", "/fba/inventory/v1/summaries", q, op="getInventorySummaries")

    def preview_listing(self, sku, marketplace_id, body):
        """PUT 带 mode=VALIDATION_PREVIEW:只校验不建品(亚马逊官方语义),按只读处理。"""
        q = {"marketplaceIds": marketplace_id, "mode": "VALIDATION_PREVIEW",
             "includedData": "identifiers,issues", "issueLocale": "en_US"}
        return self._call("PUT", f"{LISTINGS}/{self.seller_id}/{sku}", q, body, op="putListingsItem-preview")

    # ---- 写(必须 confirm) ----
    def put_listing(self, sku, marketplace_id, body, confirm=False):
        # 非预览模式 includedData 只能 issues(identifiers 会报 InvalidInput)
        q = {"marketplaceIds": marketplace_id, "includedData": "issues", "issueLocale": "en_US"}
        return self._call("PUT", f"{LISTINGS}/{self.seller_id}/{sku}", q, body,
                          op="putListingsItem", write=True, confirm=confirm)

    def patch_listing(self, sku, marketplace_id, product_type, patches, confirm=False):
        """改已建品的部分属性(如补图)。product_type 要用亚马逊当前类型(可能被 18367 改过)。"""
        q = {"marketplaceIds": marketplace_id, "includedData": "issues", "issueLocale": "en_US"}
        return self._call("PATCH", f"{LISTINGS}/{self.seller_id}/{sku}", q, {"productType": product_type, "patches": patches},
                          op="patchListingsItem", write=True, confirm=confirm)

    def delete_listing(self, sku, marketplace_id, confirm=False):
        q = {"marketplaceIds": marketplace_id, "issueLocale": "en_US"}
        return self._call("DELETE", f"{LISTINGS}/{self.seller_id}/{sku}", q,
                          op="deleteListingsItem", write=True, confirm=confirm)
