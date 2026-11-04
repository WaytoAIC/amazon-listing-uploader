#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卖家 SKU 唯一实现。

默认规则:站点-品类码-件数P-尾码,如 US-TBR-8P-JE7B;同品不同规格尾码前加规格段,换版末尾加 -R1。
别的卖家可在店铺配置换规则:"sku_rule": {"pattern": "<正则>", "max_len": 40};"any" 只查亚马逊长度上限。
主干只用确定值,同一条品每次算出同一个 SKU。件数:本 listing 明写的 attributes.number_of_items → 标题事实 → 缺了拦下等人填。
外部商品走 generate:品类码表没有的类型给建议码,尾码没有产品ID 时用内容哈希。

"""
import hashlib
import json
import re

from listing.core.paths import CONFIG

PATTERN = re.compile(r"^[A-Z]{2}-[A-Z]{3}(-[A-Z0-9]+)?-[1-9][0-9]*P-[A-Z0-9]{4}(-R[1-9][0-9]*)?$")
MAX_LEN = 40


def codes():
    return {k: v for k, v in json.loads((CONFIG / "sku_category_codes.json").read_text()).items() if not k.startswith("_")}


def make(site, product_type, pack, product_id, spec=None, rev=None):
    """→ SKU。品类码或件数缺 → ValueError(调用方拦该条,不猜)。"""
    code = codes().get(product_type)
    if not code:
        raise ValueError(f"产品类型 {product_type} 没有品类码(人加进 config/sku_category_codes.json)")
    if not pack or int(pack) < 1:
        raise ValueError("件数缺失(本 listing 与标题事实都没有),人填")
    parts = [site, code] + ([spec.upper()] if spec else []) + [f"{int(pack)}P", product_id.split("-")[-1]]
    sku = "-".join(parts) + (f"-R{rev}" if rev else "")
    problems = check(sku)
    if problems:
        raise ValueError(f"{sku}: {problems}")
    return sku


def check(sku, rule=None):
    """→ 不合规原因;None=合规。rule=None 用默认规则;见模块头。"""
    custom = isinstance(rule, dict)
    if len(sku) > ((rule.get("max_len") or MAX_LEN) if custom else MAX_LEN):
        return f"超过 {(rule.get('max_len') or MAX_LEN) if custom else MAX_LEN} 字符"
    if rule == "any":
        return None
    if custom:
        return None if re.fullmatch(rule["pattern"], sku) else f"不符合店铺规则 {rule['pattern']}"
    return None if PATTERN.match(sku) else "不符合 站点-品类码-件数P-尾码"


def suggest_code(product_type):
    """品类码表里没有的类型 → 建议 3 位码:取类型名前 3 个辅音,撞码就换后面的字母。结果进待校验清单,人认可再写进码表。"""
    taken = set(codes().values())
    letters = re.sub(r"[^A-Z]", "", product_type.upper())
    cons = re.sub(r"[AEIOU]", "", letters) or letters
    pool = (cons + letters + "XZQ")
    for a in range(len(pool)):
        for b in range(a + 1, len(pool)):
            for c in range(b + 1, len(pool)):
                code = pool[a] + pool[b] + pool[c]
                if code not in taken:
                    return code
    return hashlib.sha1(product_type.encode()).hexdigest()[:3].upper()


def pack_from_title(title):
    """标题里的件数:2 Pack / 36 Pcs / Set of 8 / Pack of 4。→ 件数或 None。"""
    t = title or ""
    m = re.search(r"\b(?:set|pack|box|bag|case)\s+of\s+(\d{1,4})\b", t, re.I) or \
        re.search(r"\b(\d{1,4})[\s-]*(?:pack|packs|pk|pcs|pc|pieces|piece|count|ct|sets)\b", t, re.I)
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def tail_of(product_id, seed):
    """尾码 4 位:产品ID 末段够用就用,否则用内容哈希,保证同一条品每次算出同一个。"""
    t = re.sub(r"[^A-Z0-9]", "", (product_id or "").split("-")[-1].upper())
    return t[-4:] if len(t) >= 4 else hashlib.sha1(seed.encode()).hexdigest()[:4].upper()


def generate(site, product_type, pack, product_id, seed, rule=None):
    """外部商品用:不要求品类码表里有、不要求内部产品ID。→ (SKU, 用了建议码没有)。店铺自定义规则对不上 → ValueError。"""
    known = codes().get(product_type)
    sku = "-".join([site, known or suggest_code(product_type), f"{int(pack)}P", tail_of(product_id, seed)])
    bad = check(sku, rule)
    if bad:
        raise ValueError(f"{sku} {bad}")
    return sku, not known
