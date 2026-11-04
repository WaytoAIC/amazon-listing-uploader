#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缺项补齐:给了信息就用,没给就生成,让用户校验。

生成的每一项都进 <批次>/待校验.csv,带来源和置信度;有生成项时 upload 停在建品前。
生成不了的明确报错,说缺什么、怎么补:品牌、UPC/EAN、合规硬项不猜;文案走生成模块(listing.cli build)或自己填。
"""
import csv
import json
import pathlib

from listing.core import classify, policy, sku as sku_rule
from listing.core.schema.shape import to_amazon
from listing.producttype.validate import missing_required, validate
from listing.submit.payload import build

TEXT_ATTRS = {"item_name", "bullet_point", "product_description"}   # 文案不在这里生成,缺了由输入契约报
ID_ATTRS = {"externally_assigned_product_identifier", "merchant_suggested_asin", "supplier_declared_has_product_identifier_exemption"}
COLUMNS = ["product_id", "字段", "生成值", "来源", "置信", "说明"]


def gaps(inp, schema):
    """schema 还缺的顶层属性(required ∪ allOf 条件必填)。"""
    attrs = build(inp, schema)["attributes"]
    miss = set(missing_required(attrs, schema))
    for e in validate(attrs, schema):
        msg = e.get("message", "")
        if msg.endswith("is a required property") and e.get("path") in ("<root>", "", None):
            miss.add(msg.split("'")[1])
    return sorted(a for a in miss if a not in attrs and a in schema.get("properties", {}))


class Filler:
    def __init__(self, classifier, store_of):
        self.classifier, self.store_of = classifier, store_of

    def estimate(self, rows):
        """这批最多要判几条(预算闸用):没写类型的,或类型缓存里能看出缺必填的。"""
        n = 0
        for _, inp, _ in rows:
            if not (inp.get("content") or {}).get("title"):
                continue
            pt = inp.get("product_type")
            try:
                schema = self.classifier.schema(inp, pt) if pt else None
                n += 1 if not pt or (schema and gaps(inp, schema)) else 0
            except (KeyError, ValueError, TypeError):
                n += 0
        return n

    def fill(self, inp):
        """就地补 inp。→ (生成项列表, 补不了的原因列表)。"""
        c, idn = inp.get("content") or {}, inp.setdefault("identity", {})
        done, errs = [], []

        def mark(field, value, source, conf, note="", layer="T4"):
            done.append({"字段": field, "生成值": json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value,
                         "来源": source, "置信": conf, "说明": note})
            inp.setdefault("provenance", {})[field] = {"layer": layer, "source": source, "note": f"{conf}置信,待用户校验 {note}"[:200]}

        if not c.get("title"):
            return done, errs     # 没标题什么都判不了,由输入契约报缺
        cfg = self.store_of((inp.get("store") or {}).get("name"))
        r = None
        if not inp.get("product_type"):
            r = self.classifier(inp, {"title": c.get("title"), "description": c.get("description"), "keyword": idn.get("item_type_keyword")})
            if r["status"] != "auto":
                errs.append(f"product_type: {r['reason']};候选 {r['candidates']},填 product_type 列重导,"
                            f"或 listing.cli rules add \"{r['query']}\" <类型> --by <谁>")
                return done, errs
            inp["product_type"] = r["product_type"]
            mark("product_type", r["product_type"], "类型判定", r["confidence"], r["reason"], "T3")
        if not idn.get("brand"):
            brands = [b for b in (cfg.get("brands") or [cfg.get("brand")]) if b]
            if len(brands) == 1:
                idn["brand"] = brands[0]
                mark("brand", brands[0], "店铺配置", "高", layer="T0")
            else:
                errs.append(f"brand: 品牌不生成(店铺备案 {brands or '未配置'}),填 brand 列或在 stores.json 配 brand")
        if not idn.get("item_type_keyword"):
            v = (r or {}).get("item_type_keyword")
            if v:
                idn["item_type_keyword"] = v
                inside = r.get("item_type_keyword_in_enum")
                mark("item_type_keyword", v, "同类竞品", "中" if inside else "低", "" if inside else "竞品在用,但不在该类型枚举里", "T3")
            elif c.get("title"):
                v = " ".join(c["title"].replace(",", " ").lower().split()[:4])
                idn["item_type_keyword"] = v
                mark("item_type_keyword", v, "标题前 4 词", "低", "对不上前台类目路径,建议换成枚举值")
        attrs = inp.setdefault("attributes", {})
        if not inp.get("sku") and inp.get("product_type"):
            pack = attrs.get("number_of_items") or sku_rule.pack_from_title(c.get("title"))
            conf = "高" if attrs.get("number_of_items") else ("中" if pack else "低")
            site = cfg.get("site") or next((k for k, v in self.markets.items() if v == inp["store"].get("marketplace_id")), "XX")
            try:
                inp["sku"], new_code = sku_rule.generate(site, inp["product_type"], pack or 1, inp.get("product_id"),
                                                         json.dumps(c, ensure_ascii=False, sort_keys=True), cfg.get("sku_rule"))
            except ValueError as e:
                errs.append(f"sku: 店铺规则下生成不了({e}),填 sku 列")
            else:
                mark("sku", inp["sku"], "SKU 规则", conf, ("品类码是建议值,认可后加进 sku_category_codes.json;" if new_code else "") + ("" if pack else "标题没件数,按 1 件"))
            if pack and not attrs.get("number_of_items"):
                attrs["number_of_items"] = pack
                mark("number_of_items", pack, "标题", "中")
        if inp.get("sku"):
            inp.setdefault("product_id", inp["sku"])
        if not idn.get("model_number") and inp.get("sku"):
            idn["model_number"] = inp["sku"].split("-")[-1]
            mark("model_number", idn["model_number"], "SKU 尾码", "高", layer="T1")
        if inp.get("product_type"):
            errs += self.fill_required(inp, r, mark, cfg)
        return done, errs

    def fill_required(self, inp, r, mark, cfg):
        schema = self.classifier.schema(inp, inp["product_type"])
        if not schema:
            return []
        mk = inp["store"]["marketplace_id"]
        raw = inp.get("raw_attributes") or {}
        for a, v in list(raw.items()):      # CSV 里 raw_attributes.<属性> 给的是平铺值
            if not isinstance(v, list):
                raw[a] = to_amazon(a, v, schema, mk)
        miss = gaps(inp, schema)
        if not miss:
            return []
        if r is None:      # 用户给了类型、缺属性:取一次竞品,顺带核对类型
            c = inp.get("content") or {}
            r = self.classifier(inp, {"title": c.get("title"), "description": c.get("description"), "keyword": inp["identity"].get("item_type_keyword")})
            if r.get("product_type") and r["product_type"] != inp["product_type"]:
                mark("product_type", inp["product_type"], "用户填写", "低", f"判定结果是 {r['product_type']}:{r['reason']}", "T1")
        values = (r.get("_attr_values") or {}).get(inp["product_type"]) or {}
        errs = []
        if ID_ATTRS & set(miss):
            if cfg.get("gtin_exemption"):
                inp["identity"]["gtin_exemption"] = True
                mark("gtin_exemption", True, "店铺配置", "高", layer="T0")
            else:
                errs.append("external_id: UPC/EAN 不生成,填 external_id_type + external_id,或店铺配 gtin_exemption")
        for a in miss:
            if a in ID_ATTRS or a in TEXT_ATTRS:
                continue
            if policy.is_hard(a):
                errs.append(f"{a}: 合规硬项不抄不猜,加一列 raw_attributes.{a} 填上")
            elif not policy.allowed(a, "T3"):      # 保修这类是卖家自己的申报,抄了等于替竞品担保
                errs.append(f"{a}: 卖家自己的申报,不抄竞品,加一列 raw_attributes.{a} 填上")
            elif a in values:
                v = [dict(x, marketplace_id=mk) for x in values[a] if isinstance(x, dict)]
                inp.setdefault("raw_attributes", {})[a] = to_amazon(a, v, schema, mk)
                mark(a, v, "同类竞品最常见值", "低", "竞品的值不一定符合你的产品", "T3")
            else:
                errs.append(f"{a}: 必填属性,竞品也没有可参考的值,加一列 raw_attributes.{a} 填上")
        return errs


def write_review(batch, rows):
    """rows=[{product_id, 字段, …}] → 合进 <批次>/待校验.csv(同一 product_id 覆盖)。→ 文件路径。"""
    p = pathlib.Path(batch) / "待校验.csv"
    old = list(csv.DictReader(p.open(encoding="utf-8-sig"))) if p.exists() else []
    ids = {r["product_id"] for r in rows}
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows([r for r in old if r["product_id"] not in ids] + rows)
    return p
