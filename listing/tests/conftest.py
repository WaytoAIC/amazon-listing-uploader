# -*- coding: utf-8 -*-
"""测试用合成 schema:亚马逊的 schema 不打包,这里按 mapping 表生成一份最小的,跑完删掉。"""
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
MK = "ATVPDKIKX0DER"
CACHE = ROOT / "listing/producttype/cache" / MK
REQUIRED = ["brand", "bullet_point", "country_of_origin", "item_name", "product_description", "supplier_declared_dg_hz_regulation"]


def _value(kind="string"):
    return {"type": "array", "items": {"type": "object", "required": ["value"],
                                       "properties": {"value": {"type": kind}, "marketplace_id": {"type": "string"}, "language_tag": {"type": "string"}}}}


def schema():
    mapping = json.loads((ROOT / "listing/core/mapping.json").read_text())
    props = {m["to"]: _value() for m in mapping["fields"]}
    for a in ("color", "regulatory_compliance_certification", "warranty_description", "item_package_quantity", "unit_count"):
        props[a] = _value()
    props["number_of_items"] = _value("integer")
    props["batteries_required"] = _value("boolean")
    props["supplier_declared_has_product_identifier_exemption"] = _value("boolean")
    for a in ("included_components", "item_package_quantity", "unit_count"):
        props[a] = _value()
    nested = ("item_package_dimensions", "item_package_weight", "externally_assigned_product_identifier", "item_width_height", "capacity",
              "item_display_dimensions", "item_dimensions")
    for a in list(props):
        if a in nested:
            del props[a]
    for a in ("main_product_image_locator", *[f"other_product_image_locator_{i}" for i in range(1, 9)]):
        props[a] = {"type": "array", "items": {"type": "object", "properties": {"media_location": {"type": "string"}, "marketplace_id": {"type": "string"}}}}
    props["item_type_keyword"]["items"]["properties"]["value"] = {"type": "string", "anyOf": [{"type": "string"}, {"type": "string", "enum": ["tablecloths", "spray-bottles"]}]}
    return {"required": REQUIRED, "properties": props}


@pytest.fixture(scope="session", autouse=True)
def synthetic_schema():
    CACHE.mkdir(parents=True, exist_ok=True)
    made = []
    for pt in ("SPRAY_BOTTLE", "KITCHEN", "TABLECLOTH"):
        for f, body in ((CACHE / f"{pt}.json", schema()), (CACHE / f"{pt}.meta.json", {"productType": pt, "version": "synthetic", "marketplaceId": MK})):
            if not f.exists():      # 用户自己拉的缓存不动
                f.write_text(json.dumps(body))
                made.append(f)
    yield
    for f in made:
        f.unlink()
