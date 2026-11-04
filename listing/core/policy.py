#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""attribute_policy.json 的运行时:属性 → 类别 → 允许的来源层 → 缺了怎么办。"""
import json
import pathlib

POLICY = json.loads((pathlib.Path(__file__).resolve().parents[1] / "config" / "attribute_policy.json").read_text())
LAYERS = ["T0", "T1", "T2", "T3", "T4"]
_CLASS_OF = {a: c for c, d in POLICY["类别"].items() for a in d["属性"]}
CONSERVATIVE = set(POLICY["类别"]["A_合规硬项"]["保守值"])
PROVENANCE = {"T0": "店铺常量/类型常量", "T1": "事实(用户提供/实测)", "T2": "AI 文案(人审)",
              "T3": "对标目录借用(估)", "T4": "AI 推断/估算(估)", "T4d": "AI 申报默认"}
ESTIMATE_LAYERS = ("T3", "T4", "T4d")


def attr_class(name):
    return _CLASS_OF.get(name, POLICY["未归类属性默认按"])


def allowed_layers(name):
    return POLICY["类别"][attr_class(name)]["允许层"]


def allowed(name, layer):
    return layer.rstrip("d") in allowed_layers(name)


def is_hard(name):
    return attr_class(name) == "A_合规硬项"


def _leaves(v):
    if isinstance(v, dict):
        return [x for vv in v.values() for x in _leaves(vv)]
    if isinstance(v, list):
        return [x for vv in v for x in _leaves(vv)]
    return [v]


def conservative(value):
    """A 类 T4 只许保守值(不适用/否/无):值里每个叶子都在保守值集合里。"""
    leaves = [x for x in _leaves(value) if x not in (None, "")]
    return bool(leaves) and all(str(x) in CONSERVATIVE for x in leaves)
