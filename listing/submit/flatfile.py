#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同一份 listing_input.json → 类目模板(flat file)xlsx,作紫鸟通道不可用时的人传备胎。

列名以美国站 Category Listing Template 口径(香水档案 38 列起点)。正式上传前仍须从 Seller Central
「库存→通过上传添加商品→下载库存文件」拿当前类目最新模板,把 Template 页列名对齐——亚马逊会改字段。
用法: python3 -m listing.submit.flatfile <input.json> <out.xlsx>
"""
import json
import pathlib
import sys

from openpyxl import Workbook

COLUMNS = ["feed_product_type", "item_sku", "external_product_id", "external_product_id_type", "item_name",
           "item_highlights", "brand_name", "manufacturer", "update_delete", "standard_price", "quantity",
           "condition_type", "product_description", "bullet_point1", "bullet_point2", "bullet_point3",
           "bullet_point4", "bullet_point5", "generic_keywords", "main_image_url", "other_image_url1",
           "other_image_url2", "other_image_url3", "other_image_url4", "other_image_url5", "other_image_url6",
           "other_image_url7", "other_image_url8", "item_type_keyword", "material_type", "size_name", "color_name",
           "item_package_quantity", "item_volume", "item_volume_unit_of_measure", "item_form", "special_feature",
           "recommended_browse_nodes", "model", "model_name", "country_of_origin", "supplier_declared_has_product_identifier_exemption"]

UNIT_FF = {"milliliters": "Milliliters", "fluid_ounces": "Fluid Ounces", "liters": "Liters"}


def row(inp):
    idn, c, a = inp["identity"], inp["content"], inp.get("attributes", {})
    img, offer, comp = inp.get("images", {}), inp.get("offer", {}), inp.get("compliance", {})
    others = img.get("others", [])
    r = {
        "feed_product_type": inp["product_type"].lower(), "item_sku": inp["sku"],
        "external_product_id": (idn.get("external_id") or {}).get("value", ""),
        "external_product_id_type": (idn.get("external_id") or {}).get("type", "").upper(),
        "item_name": c["title"], "item_highlights": c.get("highlights", ""),
        "brand_name": idn["brand"], "manufacturer": idn.get("manufacturer") or idn["brand"],
        "update_delete": "Update", "standard_price": offer.get("price", ""), "quantity": offer.get("quantity", ""),
        "condition_type": "New", "product_description": c["description"],
        "generic_keywords": c.get("search_terms", ""), "main_image_url": img.get("main", ""),
        "item_type_keyword": idn["item_type_keyword"], "material_type": a.get("material", ""),
        "size_name": a.get("size", ""), "color_name": a.get("color", ""),
        "item_package_quantity": a.get("item_package_quantity", ""),
        "item_volume": (a.get("capacity") or {}).get("value", ""),
        "item_volume_unit_of_measure": UNIT_FF.get((a.get("capacity") or {}).get("unit", ""), ""),
        "item_form": a.get("item_form", ""), "special_feature": ", ".join(a.get("special_feature", [])),
        "recommended_browse_nodes": inp.get("browse_node", ""), "model": idn.get("model_number", ""),
        "model_name": idn.get("model_name", ""), "country_of_origin": comp.get("country_of_origin", ""),
        "supplier_declared_has_product_identifier_exemption": "TRUE" if idn.get("gtin_exemption") else "",
    }
    for i, b in enumerate(c["bullets"][:5], 1):
        r[f"bullet_point{i}"] = b
    for i, u in enumerate(others[:8], 1):
        r[f"other_image_url{i}"] = u
    return [r.get(col, "") for col in COLUMNS]


def write_many(inputs, out):
    wb = Workbook()
    ws = wb.active
    ws.title = "Template"
    ws.append(COLUMNS)
    for inp in inputs:
        ws.append(row(inp))
    wb.save(out)
    return out


def write(inp, out):
    return write_many([inp], out)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    print(write(json.loads(pathlib.Path(sys.argv[1]).read_text()), sys.argv[2]))
