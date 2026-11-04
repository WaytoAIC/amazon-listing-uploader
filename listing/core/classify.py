#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产品类型判定:规则库 → 亚马逊推荐 + 同类竞品投票 → 放行或停下给人选。

信息来源不限:都先归成 facts={title, description, keyword};判定只看这些事实,不看它们从哪来。
只复刻类型/类目/属性结构,竞品文案和图片不进 listing。规则在 config/classification_rules.json。

用法:
  python3 -m listing.cli classify <csv/json> --store 店 [--run-dir …]   或 --title T [--keyword K]
  python3 -m listing.cli rules add "<词>" <产品类型> --by <谁>           人选定后记入规则库,下次 0 积分
  python3 -m listing.cli rules learn <批次>                              亚马逊改过的类型记入规则库
"""
import collections
import datetime
import json
import re

from listing.core.paths import CONFIG

RULES = CONFIG / "classification_rules.json"
INCLUDED = "summaries,productTypes,classifications,salesRanks,attributes"
# 这些属性是文案或身份,复刻结构时不看
NOT_STRUCTURE = {"item_name", "bullet_point", "product_description", "generic_keyword", "brand", "manufacturer",
                 "model_name", "model_number", "part_number", "externally_assigned_product_identifier",
                 "merchant_suggested_asin", "item_type_keyword", "item_type_name", "list_price", "purchasable_offer"}


def load_rules():
    return json.loads(RULES.read_text())


def save_rules(rules):
    RULES.write_text(json.dumps(rules, ensure_ascii=False, indent=1) + "\n")


def norm(term):
    return " ".join(sorted(re.sub(r"s$", "", w) for w in re.findall(r"[a-z0-9]+", (term or "").lower())))


def lookup(rules, term):
    """整词组相等才算命中:子串命中会把"相框挂钩"判成相框,且跳过了竞品复核。"""
    n = norm(term)
    return next((m for m in rules["mappings"] if n and n in map(norm, m["terms"])), None) if n else None


def add_mapping(rules, term, product_type, source, evidence="", item_type_keyword=None):
    n = norm(term)
    if not n:
        raise ValueError("词为空")
    today = datetime.date.today().isoformat()
    rules["mappings"] = [m for m in rules["mappings"] if n not in map(norm, m["terms"])]
    m = {"terms": [term], "product_type": product_type, "source": source, "evidence": evidence, "as_of": today}
    if item_type_keyword:
        m["item_type_keyword"] = item_type_keyword
    rules["mappings"].append(m)
    return m


def parse_items(resp, exclude=()):
    """searchCatalogItems 响应 → 同类品列表。"""
    out = []
    for it in resp.get("items") or []:
        if it.get("asin") in exclude:
            continue
        ranks = [r for g in it.get("salesRanks") or [] for k in ("classificationRanks", "displayGroupRanks") for r in g.get(k) or []]
        attrs = it.get("attributes") or {}
        out.append({"asin": it.get("asin"), "title": ((it.get("summaries") or [{}])[0].get("itemName") or "")[:120],
                    "product_type": next((p.get("productType") for p in it.get("productTypes") or [] if p.get("productType")), None),
                    "best_rank": min((r["rank"] for r in ranks if r.get("rank")), default=None),
                    "nodes": [c.get("displayName") for g in it.get("classifications") or [] for c in g.get("classifications") or []][:3],
                    "item_type_keyword": next((x.get("value") for x in attrs.get("item_type_keyword") or []), None),
                    "attrs": sorted(attrs), "attr_values": {k: v for k, v in attrs.items() if k not in NOT_STRUCTURE}})
    return out


def votes(items):
    c = collections.Counter(i["product_type"] for i in items if i["product_type"])
    n = sum(c.values())
    return [{"product_type": k, "votes": v, "share": round(v / n, 2)} for k, v in c.most_common()], n


def decide(recommended, items, rules):
    """→ {status: auto|review, product_type, confidence, reason, candidates}。纯逻辑,不调接口。"""
    d, generic = rules["decide"], set(rules["generic_types"])
    vs, n = votes(items)
    top = vs[0] if vs else None
    rec = recommended[0] if recommended else None
    cands = list(dict.fromkeys(([rec] if rec else []) + [v["product_type"] for v in vs[:4]]))
    usable = bool(top) and n >= d["min_competitors"] and top["product_type"] not in generic
    summary = f"亚马逊推荐 {rec or '无'};竞品 {n} 条," + (f"多数 {top['product_type']} {top['share']:.0%}" if top else "无类型")
    if usable and top["product_type"] == rec and top["share"] >= d["min_vote_share"]:
        return {"status": "auto", "product_type": rec, "confidence": "高", "reason": f"两路一致:{summary}", "candidates": cands}
    if usable and top["share"] >= d["strong_vote_share"]:
        return {"status": "auto", "product_type": top["product_type"], "confidence": "中", "reason": f"竞品几乎一致:{summary}", "candidates": cands}
    if top and top["product_type"] == rec and rec in generic and n >= d["min_competitors"] and top["share"] >= d["generic_vote_share"]:
        return {"status": "auto", "product_type": rec, "confidence": "中", "reason": f"两路都指向宽泛类型:{summary}", "candidates": cands}
    why = "竞品多数是宽泛类型" if top and top["product_type"] in generic else ("竞品太少" if n < d["min_competitors"] else "两路不一致")
    return {"status": "review", "product_type": None, "confidence": "低", "reason": f"{why}:{summary}", "candidates": cands}


def itk_enum(schema):
    v = schema.get("properties", {}).get("item_type_keyword", {}).get("items", {}).get("properties", {}).get("value", {})
    return [x for a in v.get("anyOf") or [] for x in a.get("enum") or []]


def itk_note(inp):
    """item_type_keyword 不在该类型枚举里 → 提示(枚举值才对应前台类目路径,亚马逊也收自由文本,所以只提示不拦)。"""
    from listing.producttype.validate import load_schema
    try:
        enum = itk_enum(load_schema(inp["product_type"], inp["store"]["marketplace_id"]))
    except (FileNotFoundError, KeyError):
        return None
    v = (inp.get("identity") or {}).get("item_type_keyword")
    return f"item_type_keyword「{v}」不在 {inp['product_type']} 的 {len(enum)} 个枚举值里,对不上前台类目路径" if enum and v not in enum else None


def _itk_ranked(items, product_type):
    vals = [i["item_type_keyword"] for i in items if i["product_type"] == product_type and i.get("item_type_keyword")]
    return [k for k, _ in collections.Counter(vals).most_common()]


def pick_item_type_keyword(items, product_type, enum=None):
    """同类型竞品里最多的 item_type_keyword;给了枚举就只认枚举内的值(枚举值才对应前台类目路径)。"""
    return next((k for k in _itk_ranked(items, product_type) if not enum or k in enum), None)


def structure(items, product_type):
    """同类型竞品的属性结构:每个属性多少竞品填了。给人审和缺项提示用,不写进 listing。"""
    same = [i for i in items if i["product_type"] == product_type]
    c = collections.Counter(a for i in same for a in i.get("attrs") or [] if a not in NOT_STRUCTURE)
    return {"competitors": len(same), "filled_by_most": sorted(a for a, v in c.items() if same and v / len(same) >= 0.5),
            "nodes": [k for k, _ in collections.Counter(x for i in same for x in i["nodes"][:1]).most_common(3)]}


def top_values(items, product_type):
    """同类型竞品每个属性最常见的值(亚马逊原样形状),给 fill 补 schema 必填用。"""
    groups = collections.defaultdict(collections.Counter)
    for i in items:
        if i["product_type"] == product_type:
            for a, v in (i.get("attr_values") or {}).items():
                groups[a][json.dumps(v, ensure_ascii=False, sort_keys=True)] += 1
    return {a: json.loads(c.most_common(1)[0][0]) for a, c in groups.items()}


def query_of(facts):
    return facts.get("keyword") or " ".join((facts.get("title") or "").replace(",", " ").split()[:8])


def classify(channel, marketplace_id, facts, rules=None, exclude=(), schema_of=None):
    """facts → 判定结果(含证据)。命中规则库 0 积分,否则 2 积分(类型推荐 + 同类搜索)。接口失败 = 停下给人,不猜。"""
    rules = rules or load_rules()
    q = query_of(facts)
    hit = lookup(rules, facts.get("keyword")) or lookup(rules, q)
    if hit:
        return {"status": "auto", "product_type": hit["product_type"], "confidence": "高", "candidates": [hit["product_type"]],
                "reason": f"规则库命中({hit['source']}):{hit.get('evidence', '')}".rstrip(":"), "credits": 0,
                "item_type_keyword": hit.get("item_type_keyword"), "query": q}
    if not channel:
        return {"status": "review", "product_type": None, "confidence": "低", "candidates": [], "credits": 0, "query": q,
                "reason": "规则库没有,且没有 API 通道可查;先 listing.cli detect 配通道,或直接填 product_type"}
    item_name = (facts.get("title") or " ".join(x for x in (facts.get("keyword"), facts.get("description")) if x))[:500]
    res = {"query": q, "credits": 0}
    rec, items, errs = [], [], []
    try:
        res["credits"] += 1
        rec = [p["name"] for p in channel.search_product_types(marketplace_id, item_name=item_name).get("productTypes", [])]
    except Exception as e:  # noqa: BLE001
        errs.append(f"类型推荐失败: {str(e)[:120]}")
    try:
        res["credits"] += 1
        items = parse_items(channel.search_catalog_items(marketplace_id, q, included_data=INCLUDED), exclude)
    except Exception as e:  # noqa: BLE001
        errs.append(f"同类搜索失败: {str(e)[:120]}")
    res.update(decide(rec, items, rules), recommended=rec, votes=votes(items)[0][:5])
    if errs:
        res.update(status="review", product_type=None, confidence="低", reason="; ".join(errs))
    res["competitors"] = [{k: i[k] for k in ("asin", "title", "product_type", "best_rank", "nodes", "item_type_keyword")} for i in items[:10]]
    pt = res["product_type"]
    if pt:
        enum = schema_of(pt) if schema_of else None
        inside = pick_item_type_keyword(items, pt, itk_enum(enum) if enum else None)
        ranked = _itk_ranked(items, pt)
        res["item_type_keyword"] = inside or (ranked[0] if ranked else None)
        res["item_type_keyword_in_enum"] = bool(inside)
        res["structure"] = structure(items, pt)
    res["_attr_values"] = {pt_: top_values(items, pt_) for pt_ in {i["product_type"] for i in items if i["product_type"]}}
    return res


def learn_batch(batch, rules=None):
    """批次里亚马逊改过类型的条目 → 规则库。→ 记入条数。"""
    from listing.engine import batch as eng
    rules = rules or load_rules()
    items = eng.load_batch(batch)
    st = eng.load_state(batch, items)
    n = 0
    for pid, rec in st["items"].items():
        pt = (rec.get("readback") or {}).get("pt_amazon")
        term = (items.get(pid, {}).get("identity") or {}).get("item_type_keyword")
        if pt and term:
            add_mapping(rules, term, pt, "亚马逊回读", f"{pid} 建品后亚马逊改为此类型")
            n += 1
    save_rules(rules)
    return n
