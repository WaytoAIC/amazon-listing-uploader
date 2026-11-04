#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上架结果的出口(可插拔):只把 live 条目交给 Sink。

- 结果文件 <批次>/results.json + results.csv 每次跑完都刷新(listing_result 契约 + state/reason/fnsku),全部条目都在,不管哪个 Sink。
- Sink 决定 writeback 阶段把 live 条目送到哪:默认 file(结果文件就是交付物);
  店铺配置 "result_sink" 或 --sink 换,名字查 SINKS,也可写 "包.模块:类"。
Sink 协议:构造无参;write(rows, dry_run) → (已写条数, [没写的 product_id])。
rows 每项 {pid, input, input_path, result, fnsku, readback}。
"""
import csv
import importlib
import json


SINKS = {"file": "listing.output:FileSink"}
CSV_COLS = ["product_id", "sku", "store", "state", "ok", "asin", "fnsku", "listing_status", "reason", "ts", "run_dir"]
MODE_OF = {"build": "local", "import": "local", "local": "local", "preview": "preview", "put": "put", "readback": "get",
           "writeback": "get", "images": "put", "flatfile": "flatfile"}
STAGE_KEY = ("readback", "put", "preview", "local")


class FileSink:
    def write(self, rows, dry_run=False):
        return len(rows), []   # 结果文件引擎每轮都刷


def open_sink(name):
    target = SINKS.get(name, name)
    if ":" not in target:
        raise ValueError(f"未知结果出口 {name},可选 {list(SINKS)} 或 包.模块:类")
    mod, cls = target.split(":", 1)
    return getattr(importlib.import_module(mod), cls)()


def item_result(pid, inp, rec, batch):
    """一条品的最新结果,按 listing_result 契约。"""
    done = next((rec[k] for k in STAGE_KEY if rec.get(k)), {})
    rb = rec.get("readback") or {}
    exported = rec.get("state") == "exported"
    return {"product_id": pid, "sku": inp.get("sku", ""), "store": (inp.get("store") or {}).get("name", ""),
            "marketplace_id": (inp.get("store") or {}).get("marketplace_id"),
            "mode": "flatfile" if exported else MODE_OF.get(rec.get("stage"), "local"),
            "ok": rec.get("state") in ("live", "exported", "previewed", "validated", "built", "submitted", "readback_pending"),
            "status": done.get("status"), "asin": rb.get("asin"), "listing_status": rb.get("listing_status"),
            "issues": done.get("issues") or [], "local_errors": (rec.get("local") or {}).get("errors") or [],
            "ts": (rec.get("history") or [{}])[-1].get("ts", ""), "run_dir": str(batch / "runs" / pid),
            "state": rec.get("state"), "reason": rec.get("reason"), "fnsku": rb.get("fnsku")}


def write_results(batch, items, st):
    res = [item_result(pid, items.get(pid) or {}, rec, batch) for pid, rec in sorted(st["items"].items())]
    (batch / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    with (batch / "results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, CSV_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(dict(r, listing_status=" ".join(r["listing_status"] or [])) for r in res)
    return res
