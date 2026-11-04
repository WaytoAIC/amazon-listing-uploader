#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平铺值 → 亚马逊属性形状,从产品类型 schema 递归推导。

亚马逊每个属性都是 [{…, marketplace_id}] 数组,里面可能再套对象/数组(closure.type[]、
purchasable_offer.our_price[].schedule[]、item_package_dimensions.length{value,unit}…)。
调用方只给"人话"平铺值,形状全由 schema 定:
  - marketplace_id / language_tag 在任何一层出现都自动填;
  - 标量遇到有 value 子字段的对象 → 进 value;遇到只有一个非元字段的对象 → 穿透进那个字段(closure: "Elastic");
  - 对象里 schema 不认识的兄弟键(如 dimensions 的 unit)往下继承,给 {value, unit} 子对象补 unit;
  - 平铺列表遇到带 value 的条目 → 一条一个(bullet_point);条目没有 value → 整个列表往下传;
  - 按 schema type 纠类型("50"→50),enum 大小写纠正("elastic"→"Elastic")。
没有 schema(或 schema 不认识该属性)时按 form 标签(mapping.json)兜底成最常见形状。
"""

LANG = "en_US"
META = ("marketplace_id", "language_tag")
EMPTY = (None, "", [], {})


def _deref(node, root):
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/"):
            break
        tgt = root
        for part in ref[2:].split("/"):
            tgt = tgt.get(part, {})
        node = {**tgt, **{k: v for k, v in node.items() if k != "$ref"}}
    return node or {}


def _type(sub):
    t = sub.get("type")
    if t:
        return t
    for k in ("anyOf", "oneOf"):
        for alt in sub.get(k) or []:
            if alt.get("type"):
                return alt["type"]
    return None


def _strict_enum(sub):
    """只有"必须取枚举值"时才返回枚举;anyOf 里有自由文本分支(brand/material 等建议枚举)返回 None——
    这类值大小写有意义(注册品牌 examplebrand 不能被纠成 examplebrand)。"""
    if "enum" in sub:
        return sub["enum"]
    alts = (sub.get("anyOf") or []) + (sub.get("oneOf") or [])
    if alts and all("enum" in a for a in alts):
        return [e for a in alts for e in a["enum"]]
    return None


def coerce(sub, v):
    t = _type(sub)
    try:
        if t == "integer" and not isinstance(v, bool):
            v = int(float(v))
        elif t == "number" and isinstance(v, str):
            f = float(v)
            v = int(f) if f.is_integer() and "." not in v else f
        elif t == "boolean" and not isinstance(v, bool):
            v = str(v).strip().lower() in ("true", "yes", "1", "y")
        elif t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
    except (TypeError, ValueError):
        return v
    en = _strict_enum(sub)
    if en and v not in en and isinstance(v, str):
        hit = [e for e in en if isinstance(e, str) and e.lower() == v.strip().lower()]
        if hit:
            v = hit[0]
    return v


class ShapeError(ValueError):
    pass


def _obj(sch, v, root, mk, inherit):
    props = {k: _deref(p, root) for k, p in (sch.get("properties") or {}).items()}
    real = [k for k in props if k not in META]
    out = {}
    if isinstance(v, dict):
        extra = {k: x for k, x in v.items() if k not in props}
        inh = {**inherit, **extra}
        for k in real:
            if k in v and v[k] not in EMPTY:
                out[k] = _node(props[k], v[k], root, mk, inh)
            elif k in inh and _type(props[k]) not in ("object", "array"):
                out[k] = coerce(props[k], inh[k])
    elif "value" in props:
        out["value"] = _node(props["value"], v, root, mk, inherit)
        for k in real:
            if k != "value" and k in inherit and _type(props[k]) not in ("object", "array"):
                out[k] = coerce(props[k], inherit[k])
    elif len(real) == 1:
        out[real[0]] = _node(props[real[0]], v, root, mk, inherit)
    else:
        raise ShapeError(f"标量 {v!r} 放不进多字段对象 {real}")
    if "marketplace_id" in props:
        out["marketplace_id"] = mk
    if "language_tag" in props:
        out["language_tag"] = LANG
    return out


def _node(sub, v, root, mk, inherit):
    sub = _deref(sub, root)
    t = _type(sub)
    if t == "array":
        it = _deref(sub.get("items") or {}, root)
        if _type(it) == "object" or it.get("properties"):
            vals = v if isinstance(v, list) else [v]
            return [_obj(it, x, root, mk, inherit) for x in vals if x not in EMPTY]
        vals = v if isinstance(v, list) else [v]
        return [coerce(it, x) for x in vals]
    if t == "object" or sub.get("properties"):
        return _obj(sub, v, root, mk, inherit)
    return coerce(sub, v)


def _is_amazon_shaped(v):
    return isinstance(v, list) and v and all(isinstance(x, dict) and "marketplace_id" in x for x in v)


def to_amazon(attr, flat, schema, marketplace_id, form=None):
    """一个属性的平铺值 → 亚马逊数组形状。已经是亚马逊形状的(带 marketplace_id)只改写 marketplace_id。"""
    if _is_amazon_shaped(flat):
        return [dict(x, marketplace_id=marketplace_id) for x in flat]
    prop = ((schema or {}).get("properties") or {}).get(attr)
    if prop is None:
        return by_form(flat, form, marketplace_id)
    prop = _deref(prop, schema)
    it = _deref(prop.get("items") or {}, schema)
    props = it.get("properties") or {}
    if isinstance(flat, list) and ("value" in props or all(isinstance(x, dict) for x in flat)):
        vals = flat
    else:
        vals = [flat]
    return [_obj(it, x, schema, marketplace_id, {}) for x in vals if x not in EMPTY]


def by_form(v, form, mk):
    """没有 schema 时的兜底形状(form 标签见 core/mapping.json)。"""
    if form == "text":
        return [{"value": v, "language_tag": LANG, "marketplace_id": mk}]
    if form == "list":
        return [{"value": x, "language_tag": LANG, "marketplace_id": mk} for x in (v if isinstance(v, list) else [v])]
    if form in ("measure", "object"):
        return [dict(v, marketplace_id=mk)]
    if form == "dimensions":
        u = v.get("unit")
        return [dict({k: {"value": x, "unit": u} for k, x in v.items() if k != "unit"}, marketplace_id=mk)]
    return [{"value": v, "marketplace_id": mk}]
