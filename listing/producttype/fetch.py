#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拉取亚马逊产品类型定义并缓存()。花紫鸟积分;原始响应落 run_dir。

用法:
  python3 -m listing.producttype.fetch SPRAY_BOTTLE --store my-store [--marketplace ATVPDKIKX0DER] [--run-dir runs/…]
  python3 -m listing.producttype.fetch --search "Travel Perfume Bottles 10ml …" --store my-store
缓存: listing/producttype/cache/<marketplace>/<PT>.json + <PT>.meta.json(版本/校验和/as-of/属性分组)
"""
import argparse
import base64
import datetime
import hashlib
import json
import pathlib

from listing.channels import open_channel

CACHE = pathlib.Path(__file__).resolve().parent / "cache"


def search(api, marketplace_id, item_name):
    d = api.search_product_types(marketplace_id, item_name=item_name)
    return [(p["name"], p.get("displayName")) for p in d.get("productTypes", [])]


def fetch(api, product_type, marketplace_id, requirements="LISTING"):
    d = api.get_product_type_definition(product_type, marketplace_id, requirements=requirements)
    link = d["schema"]["link"]["resource"]
    data = api.download(link)  # SSL 断流退避重试
    md5 = base64.b64encode(hashlib.md5(data).digest()).decode()
    if md5 != d["schema"]["checksum"]:
        raise RuntimeError("schema 校验和不符,下载不完整")
    out = CACHE / marketplace_id
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{product_type}.json").write_bytes(data)
    meta = {"productType": product_type, "marketplaceId": marketplace_id,
            "version": d["productTypeVersion"]["version"], "latest": d["productTypeVersion"].get("latest"),
            "requirements": requirements, "requirementsEnforced": d.get("requirementsEnforced"),
            "locale": d.get("locale"), "checksum": d["schema"]["checksum"],
            "as_of": datetime.date.today().isoformat(), "seller_specific": True,
            "propertyGroups": {k: v.get("propertyNames") for k, v in d.get("propertyGroups", {}).items()}}
    (out / f"{product_type}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("product_type", nargs="?")
    ap.add_argument("--search")
    ap.add_argument("--store", required=True)
    ap.add_argument("--marketplace", default="ATVPDKIKX0DER")
    ap.add_argument("--run-dir", default=f"runs/{datetime.date.today().isoformat()}-上架/producttype")
    a = ap.parse_args()
    print("⚠️ 接下来的接口调用将消耗紫鸟积分。")
    api = open_channel(a.store, run_dir=a.run_dir)
    if a.search:
        for name, disp in search(api, a.marketplace, a.search):
            print(name, "|", disp)
    if a.product_type:
        print(json.dumps(fetch(api, a.product_type, a.marketplace), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
