#!/usr/bin/env python3
# -*- coding: utf-8 -*-
""" 命令行:输入契约 → 本地校验 → 紫鸟 SP-API 代理(预览/建品/回读/删除)。

用法:
  python3 -m listing.submit.run <input.json> --mode local                  # 零积分:契约+schema 本地校验
  python3 -m listing.submit.run <input.json> --mode preview                # L0:VALIDATION_PREVIEW,不建品(花积分)
  python3 -m listing.submit.run <input.json> --mode put --yes "<确认语>"   # L1/L2:真建品(写,必须人确认)
  python3 -m listing.submit.run <input.json> --mode get                    # 回读
  python3 -m listing.submit.run <input.json> --mode delete --yes "<确认语>" # 删除(写,必须人确认)
  可选: --sku 覆盖 SKU | --run-dir 留档目录(默认 runs/<今天>-上架/<product_id>) | --force 本地校验不过也发

--yes 的值必须原样写负责人的确认语(如 "负责人 11-03 确认建测试品"),进留档;没有它写方法根本不会发出去。
退出码: 0=ok;1=有 ERROR 级 issue / 本地校验失败;2=用法错。
"""
import argparse
import datetime
import json
import pathlib
import sys

import jsonschema

from listing.producttype.validate import load_schema, validate, missing_required, unknown_attributes
from listing.submit.payload import build
from listing.channels import ChannelError, open_channel, summarize_issues

HERE = pathlib.Path(__file__).resolve().parent.parent
INPUT_SCHEMA = json.loads((HERE / "schema" / "listing_input.json").read_text())
RESULT_SCHEMA = json.loads((HERE / "schema" / "listing_result.json").read_text())


def local_check(inp, dropped=None, require_schema=True):
    """零积分本地闸。dropped 给了列表,就把被 schema 剪掉的非空输入属性名写进去(不再静默剪)。
    require_schema=False(xlsx 通道拉不到 schema):没缓存就只验契约。"""
    jsonschema.validate(inp, INPUT_SCHEMA)
    try:
        schema = load_schema(inp["product_type"], inp["store"]["marketplace_id"])
    except FileNotFoundError:
        if require_schema:
            raise
        return build(inp), []
    payload = build(inp, schema, dropped)
    attrs = payload["attributes"]
    errs = [{"path": "<root>", "message": f"缺必填 {k}"} for k in missing_required(attrs, schema)]
    errs += [{"path": k, "message": "schema 里没有这个属性"} for k in unknown_attributes(attrs, schema)]
    errs += validate(attrs, schema)
    return payload, errs


def result(inp, mode, run_dir, ok, status=None, issues=None, local_errors=None, asin=None, listing_status=None):
    r = {"product_id": inp["product_id"], "sku": inp["sku"], "store": inp["store"]["name"],
         "marketplace_id": inp["store"]["marketplace_id"], "mode": mode, "ok": ok, "status": status,
         "asin": asin, "listing_status": listing_status, "issues": issues or [], "local_errors": local_errors or [],
         "ts": datetime.datetime.now().isoformat(timespec="seconds"), "run_dir": str(run_dir)}
    jsonschema.validate(r, RESULT_SCHEMA)
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--mode", required=True, choices=["local", "preview", "put", "get", "delete"])
    ap.add_argument("--sku")
    ap.add_argument("--run-dir")
    ap.add_argument("--yes", default=None, help="写操作的人工确认语(原样进留档)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)

    inp = json.loads(pathlib.Path(a.input).read_text())
    if a.sku:
        inp["sku"] = a.sku
    run_dir = pathlib.Path(a.run_dir or f"runs/{datetime.date.today().isoformat()}-上架/{inp['product_id']}")
    run_dir.mkdir(parents=True, exist_ok=True)
    mk, sku = inp["store"]["marketplace_id"], inp["sku"]

    payload, errs = (None, [])
    if a.mode in ("local", "preview", "put"):
        payload, errs = local_check(inp)
        (run_dir / f"payload-{a.mode}-{sku}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
        if a.mode == "local":
            r = result(inp, "local", run_dir, ok=not errs, local_errors=errs)
            print(json.dumps(r, ensure_ascii=False, indent=1))
            return 0 if r["ok"] else 1
        if errs and not a.force:
            r = result(inp, a.mode, run_dir, ok=False, local_errors=errs)
            print(json.dumps(r, ensure_ascii=False, indent=1))
            print("本地校验未过,不发请求(--force 可强发)", file=sys.stderr)
            return 1

    if a.mode == "put":
        from listing import stores
        from listing.core.sku import check
        bad = check(sku, stores.view(inp["store"]["name"]).get("sku_rule"))
        if bad and not a.force:
            print(f"SKU {sku} {bad};规则见 listing/core/sku.py(已建品的回读/删除不受影响)", file=sys.stderr)
            return 1
    if a.mode in ("put", "delete"):
        if not a.yes:
            print(f"{a.mode} 是写操作(会改示例店 Listing),必须 --yes \"<确认语>\"", file=sys.stderr)
            return 2
        (run_dir / f"confirm-{a.mode}-{sku}.txt").write_text(
            f"{datetime.datetime.now().isoformat(timespec='seconds')} mode={a.mode} sku={sku} 确认语: {a.yes}\n")

    print("⚠️ 接下来的接口调用将消耗紫鸟积分。", file=sys.stderr)
    api = open_channel(inp["store"]["name"], run_dir=run_dir)

    if a.mode == "preview":
        resp = api.preview_listing(sku, mk, payload)
        status, issues = summarize_issues(resp)
        ok = status == "ACCEPTED" or not any(i["severity"] == "ERROR" for i in issues)
        r = result(inp, "preview", run_dir, ok=ok, status=status, issues=issues, local_errors=errs)
    elif a.mode == "put":
        resp = api.put_listing(sku, mk, payload, confirm=True)
        status, issues = summarize_issues(resp)
        ok = status == "ACCEPTED"
        r = result(inp, "put", run_dir, ok=ok, status=status, issues=issues, local_errors=errs)
    elif a.mode == "get":
        try:
            resp = api.get_listing(sku, mk)
        except ChannelError as e:  # 删除后/从未建过:亚马逊回 NOT_FOUND,按"不存在"报而不是抛栈
            if "NOT_FOUND" in str(e):
                r = result(inp, "get", run_dir, ok=False, status="NOT_FOUND")
                print(json.dumps(r, ensure_ascii=False, indent=1))
                return 1
            raise
        summ = resp.get("summaries") or []
        asin = summ[0].get("asin") if summ else None
        lst = [s.get("status") for s in summ] if summ else None
        _, issues = summarize_issues(resp)
        r = result(inp, "get", run_dir, ok=bool(summ), status=None, issues=issues, asin=asin,
                   listing_status=[x for s in (lst or []) for x in (s or [])] or lst)
    else:
        resp = api.delete_listing(sku, mk, confirm=True)
        status, issues = summarize_issues(resp)
        r = result(inp, "delete", run_dir, ok=status == "ACCEPTED", status=status, issues=issues)

    (run_dir / f"result-{a.mode}-{sku}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
