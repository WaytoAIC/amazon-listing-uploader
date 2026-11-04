#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地按亚马逊产品类型 JSON Schema 校验 attributes()。

- schema 来自 listing/producttype/cache/<marketplace>/<productType>.json(由 fetch.py 拉取)
- 亚马逊 meta-schema 在 Draft 2019-09 之上加了 maxUtf8ByteLength / selectors / enumNames 等自定义关键字,
  标准校验器忽略它们;这里只补 maxUtf8ByteLength(ST/描述字节上限常踩)。
- 本地校验是零积分的第一闸,过了再去 VALIDATION_PREVIEW(第二闸,花积分)。

用法: python3 -m listing.producttype.validate <payload.json> [--marketplace ATVPDKIKX0DER]
"""
import json
import pathlib
import sys

import jsonschema
from jsonschema import Draft201909Validator, validators

CACHE = pathlib.Path(__file__).resolve().parent / "cache"


def load_schema(product_type, marketplace_id):
    p = CACHE / marketplace_id / f"{product_type}.json"
    if not p.exists():
        raise FileNotFoundError(f"schema 未缓存: {p};先跑 python3 -m listing.producttype.fetch {product_type}")
    return json.loads(p.read_text())


def load_meta(product_type, marketplace_id):
    p = CACHE / marketplace_id / f"{product_type}.meta.json"
    return json.loads(p.read_text()) if p.exists() else {}


def _max_utf8(validator, limit, instance, schema):
    if isinstance(instance, str) and len(instance.encode("utf-8")) > limit:
        yield jsonschema.ValidationError(f"超过 {limit} UTF-8 字节(实际 {len(instance.encode('utf-8'))})")


def _multiple_of(validator, db, instance, schema):
    """标准 multipleOf 用浮点除法,18.99/0.01=1898.9999999999998 误报;按 1e-6 容差判。"""
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        q = instance / db
        if abs(q - round(q)) > 1e-6:
            yield jsonschema.ValidationError(f"{instance} is not a multiple of {db}")


AmazonValidator = validators.extend(Draft201909Validator, {"maxUtf8ByteLength": _max_utf8, "multipleOf": _multiple_of})


def validate(attributes, schema):
    """→ [{path, message}];空列表=本地通过。"""
    v = AmazonValidator(schema)
    out = []
    for e in sorted(v.iter_errors(attributes), key=lambda e: list(e.absolute_path)):
        path = "/".join(str(x) for x in e.absolute_path) or "<root>"
        msg = e.message
        if len(msg) > 300:
            msg = msg[:300] + "…"
        out.append({"path": path, "message": msg})
    return out


def missing_required(attributes, schema):
    return [k for k in schema.get("required", []) if k not in attributes]


def unknown_attributes(attributes, schema):
    return [k for k in attributes if k not in schema.get("properties", {})]


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    mk = "ATVPDKIKX0DER"
    if "--marketplace" in argv:
        mk = argv[argv.index("--marketplace") + 1]
    payload = json.loads(pathlib.Path(argv[0]).read_text())
    attrs = payload.get("attributes", payload)
    pt = payload.get("productType") or argv[argv.index("--product-type") + 1]
    schema = load_schema(pt, mk)
    miss, unk, errs = missing_required(attrs, schema), unknown_attributes(attrs, schema), validate(attrs, schema)
    print(json.dumps({"productType": pt, "missing_required": miss, "unknown": unk, "errors": errs},
                     ensure_ascii=False, indent=1))
    return 1 if (miss or unk or errs) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
