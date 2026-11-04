#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已生成好的 Listing → 输入契约(listing_input.json)→ 批次目录。上传的入口,不依赖任何生成链。

支持 .json(一条或数组)与 .csv。CSV 列名 = 友好名(ALIASES)或契约路径(identity.brand / attributes.capacity.value),
类型由契约 schema 推:数字/布尔自动转,数组用 | 分隔,raw_attributes 写 JSON。空格子=不填;不认识的列整批报错,不静默丢。
示例 listing/fixtures/sample_upload.csv。
"""
import csv
import hashlib
import io
import json
import pathlib
import re

from jsonschema import Draft201909Validator

from listing.core.paths import LISTING

SCHEMA = json.loads((LISTING / "schema" / "listing_input.json").read_text())
MAPPING = json.loads((LISTING / "core" / "mapping.json").read_text())
MARKETPLACES = {"US": "ATVPDKIKX0DER", "CA": "A2EUQ1WTGCTBG2", "MX": "A1AM78C64UM0Y8", "UK": "A1F83G8C2ARO7P",
                "DE": "A1PA6795UKMFR9", "FR": "A13V1IB3VIYZZH", "IT": "APJ6JRA9NG5V4", "ES": "A1RKKUPIHCS9HS", "JP": "A1VC38T7YXB528"}
ALIASES = {
    "store": "store.name", "marketplace": "store.marketplace_id",
    "brand": "identity.brand", "manufacturer": "identity.manufacturer", "item_type_keyword": "identity.item_type_keyword",
    "gtin_exemption": "identity.gtin_exemption", "external_id_type": "identity.external_id.type",
    "external_id": "identity.external_id.value", "model_number": "identity.model_number", "model_name": "identity.model_name",
    "title": "content.title", "highlights": "content.highlights", "description": "content.description",
    "search_terms": "content.search_terms", "material": "attributes.material", "color": "attributes.color",
    "size": "attributes.size", "number_of_items": "attributes.number_of_items",
    "country_of_origin": "compliance.country_of_origin", "dg_hz_regulation": "compliance.dg_hz_regulation",
    "batteries_required": "compliance.batteries_required", "main_image": "images.main", "other_images": "images.others",
    "ai_temporary_image": "images.ai_temporary", "skip_offer": "offer.skip_offer", "price": "offer.price",
    "list_price": "offer.list_price", "quantity": "offer.quantity", "fulfillment_channel_code": "offer.fulfillment_channel_code",
    "merchant_shipping_group": "offer.merchant_shipping_group", "package_weight": "package.weight.value",
    "package_weight_unit": "package.weight.unit", "package_length": "package.dimensions.length",
    "package_width": "package.dimensions.width", "package_height": "package.dimensions.height",
    "package_dimension_unit": "package.dimensions.unit",
}
BULLET = re.compile(r"^bullet_?([1-5])$")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
TRUE, FALSE = {"1", "true", "yes", "y", "是"}, {"0", "false", "no", "n", "否", ""}


def _node(path):
    """契约路径 → schema 节点;不在契约里 → None。attributes 是开放段,只认映射表里接得住的。"""
    node = SCHEMA
    for key in path.split("."):
        node = (node.get("properties") or {}).get(key)
        if node is None:
            mapped = {m["from"] for m in MAPPING["fields"]}
            return {"type": "string"} if path in mapped else None
    return node


def _coerce(raw, node):
    t = node.get("type")
    if t == "integer":
        return int(raw)
    if t == "number":
        return float(raw)
    if t == "boolean":
        v = raw.strip().lower()
        if v not in TRUE | FALSE:
            raise ValueError(f"不是布尔值: {raw}")
        return v in TRUE
    if t == "array":
        items = [x.strip() for x in raw.split("|") if x.strip()]
        return [_coerce(x, node["items"]) for x in items] if node.get("items", {}).get("type") != "string" else items
    if t == "object":
        return json.loads(raw)
    return raw


def _set(d, path, v):
    keys = path.split(".")
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = v


def resolve_columns(header):
    """表头 → {列名: 契约路径};不认识的列报错(打错一个列名就少传一个字段,不能静默)。"""
    out, bad = {}, []
    for col in header:
        key = (col or "").strip()
        low = key.lower()
        if not key:
            continue
        if BULLET.match(low):
            out[col] = f"bullet{BULLET.match(low).group(1)}"
        elif low in ("product_id", "sku", "product_type", "notes", "raw_attributes", "requirements"):
            out[col] = low
        elif low in ALIASES:
            out[col] = ALIASES[low]
        elif _node(key):
            out[col] = key
        else:
            bad.append(key)
    if bad:
        raise ValueError(f"不认识的列 {bad};列名见 listing/core/contract.py ALIASES 或用契约路径(亚马逊原生属性放 raw_attributes)")
    return out


def row_to_input(row, columns, store=None, marketplace=None, source=None):
    """一行 CSV → (输入契约, 错误列表)。"""
    inp, errs, bullets = {}, [], {}
    for col, path in columns.items():
        raw = (row.get(col) or "").strip()
        if not raw:
            continue
        if path.startswith("bullet"):
            bullets[path] = raw
            continue
        try:
            _set(inp, path, _coerce(raw, _node(path) or {}))
        except ValueError as e:
            errs.append(f"{col}: {e}")
    if bullets:
        inp.setdefault("content", {})["bullets"] = [bullets[k] for k in sorted(bullets)]
    return normalize(inp, store, marketplace, source), errs


def normalize(inp, store=None, marketplace=None, source=None):
    """补默认:店铺/站点取命令行,站点写 US 也行,产品ID 缺了用 SKU,没有报价按 skip_offer。"""
    st = inp.setdefault("store", {})
    if store:
        st.setdefault("name", store)
    if marketplace:
        st.setdefault("marketplace_id", marketplace)
    st["marketplace_id"] = MARKETPLACES.get(str(st.get("marketplace_id", "")).upper(), st.get("marketplace_id"))
    if inp.get("sku"):
        inp.setdefault("product_id", inp["sku"])
    offer = inp.setdefault("offer", {})
    if "price" not in offer:
        offer.setdefault("skip_offer", True)
    if source and inp.get("content"):
        inp["content"].setdefault("source", source)
    return inp


def validate_input(inp):
    """→ [错误文案];空=符合契约。"""
    errs = []
    for e in sorted(Draft201909Validator(SCHEMA).iter_errors(inp), key=lambda e: list(e.absolute_path)):
        path = ".".join(str(x) for x in e.absolute_path) or "<root>"
        errs.append(f"{path}: {e.message[:200]}")
    pid = inp.get("product_id") or ""
    if pid and not SAFE_ID.match(pid):
        errs.append(f"product_id: {pid} 只能用字母数字和 . _ -(它是批次里的文件名)")
    return errs


def _read_csv(path):
    data = pathlib.Path(path).read_bytes()
    for enc in ("utf-8-sig", "gb18030"):   # Excel 存的 CSV 经常是 GBK
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path} 既不是 UTF-8 也不是 GBK")


def from_csv(path, store=None, marketplace=None):
    """→ [(行号, 输入, 错误列表)];结构错(列名)直接抛。"""
    rd = csv.DictReader(io.StringIO(_read_csv(path), newline=""))
    columns = resolve_columns(rd.fieldnames or [])
    out = []
    for row in rd:
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        inp, errs = row_to_input(row, columns, store, marketplace, f"csv:{pathlib.Path(path).name}")
        out.append((rd.line_num, inp, errs + validate_input(inp)))
    return out


def from_json(path, store=None, marketplace=None):
    d = json.loads(pathlib.Path(path).read_text())
    rows = d if isinstance(d, list) else [d]
    out = []
    for i, inp in enumerate(rows, 1):
        inp = normalize(inp, store, marketplace)
        out.append((i, inp, validate_input(inp)))
    return out


def load_file(path, store=None, marketplace=None):
    fn = from_csv if str(path).lower().endswith(".csv") else from_json
    return fn(path, store, marketplace)


def complete(rows, batch, filler):
    """缺项的行走 core/fill:给了就用,没给就生成。按原始内容缓存,同一文件重导不重花积分。→ (新行, 待校验项, 生成了新项没有)。"""
    cache = pathlib.Path(batch) / "cache" / "fill"
    cache.mkdir(parents=True, exist_ok=True)
    from listing.core import classify
    version = len(classify.load_rules()["mappings"])     # 人 rules add 之后要重判

    def path(inp):
        raw = json.dumps(inp, ensure_ascii=False, sort_keys=True).encode()
        return cache / f"{hashlib.sha1(raw).hexdigest()[:16]}-{version}.json"

    files = [path(inp) for _, inp, _ in rows]
    todo = [r for r, f in zip(rows, files) if not f.exists()]
    n = filler.estimate(todo)
    if n and not filler.classifier.budget(n):
        raise ValueError(f"{n} 条要判定产品类型,超预算;填 product_type 列或调高 --budget")
    out, review, fresh = [], [], False
    for (line, inp, errs), f in zip(rows, files):
        before = validate_input(inp)
        kept = [e for e in errs if e not in before]
        if f.exists():
            saved = json.loads(f.read_text())
            done, reasons, inp = saved["done"], saved["errs"], saved["inp"]
        else:
            done, reasons = filler.fill(inp)
            fresh = fresh or bool(done)
            f.write_text(json.dumps({"done": done, "errs": reasons, "inp": inp}, ensure_ascii=False))
        out.append((line, inp, kept + reasons + ([] if reasons else validate_input(inp))))
        if not reasons:
            review += [dict(d, product_id=inp.get("product_id") or f"第{line}行") for d in done]
    return out, review, fresh


def import_batch(src, batch, store=None, marketplace=None, filler=None):
    """文件 → 批次目录:合契约的落 <产品ID>.json(状态 built),不合的记 failed 带原因。已进店铺的条目不覆盖。
    filler=缺项补齐(core/fill,见 cli)。→ (导入数, 失败数, 待校验数)。一个批次只能一家店。"""
    from listing.engine import batch as eng
    rows = load_file(src, store, marketplace)
    batch = pathlib.Path(batch)
    review, fresh = [], False
    if filler:
        rows, review, fresh = complete(rows, batch, filler)
    names = {i["store"].get("name") for _, i, e in rows if not e}
    if len(names) > 1:
        raise ValueError(f"一个批次只能一家店,文件里有 {sorted(names)};按店拆开")
    seen = set()
    for line, inp, errs in rows:
        for key in ("product_id", "sku"):
            v = inp.get(key)
            if v and (key, v) in seen:
                errs.append(f"{key}: {v} 在文件里重复")
            seen.add((key, v))
    batch.mkdir(parents=True, exist_ok=True)
    items = eng.load_batch(batch)
    st = eng.load_state(batch, items)
    ok = bad = 0
    for line, inp, errs in rows:
        pid = inp.get("product_id") or inp.get("sku") or f"第{line}行"
        rec = st["items"].setdefault(pid, {"history": []})
        if rec.get("state") in ("submitted", "readback_pending", "live", "exported"):
            print(f"… {pid} 已是 {rec['state']},不覆盖")
            continue
        if not errs and items.get(pid) == inp and rec.get("state") not in (None, "failed"):
            continue   # 没变的条目保留进度(upload 第二遍带 --yes 时不回退)
        state = "failed" if errs else "built"
        rec.update(state=state, stage="import", reason="; ".join(errs)[:500] if errs else None)
        rec.setdefault("history", []).append({"state": state, "ts": eng.now(), "stage": "import", "note": f"来自 {src}"})
        if errs:
            bad += 1
            print(f"✗ 第{line}行 {pid}: " + "; ".join(errs))
            continue
        (batch / f"{pid}.json").write_text(json.dumps(inp, ensure_ascii=False, indent=1))
        ok += 1
    eng.save_state(batch, st)
    print(f"导入 {ok} 条,不合契约 {bad} 条 → {batch}")
    if review:
        from listing.core.fill import write_review
        print(f"⚠️ 生成了 {len(review)} 项,请校验 {write_review(batch, review)}")
    return ok, bad, len(review) if fresh else 0
