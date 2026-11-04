#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量上架一个入口。Listing 自备(CSV/JSON),这里负责校验、补齐和上传。

上传:
  python3 -m listing.cli detect                                看手上有什么通道,给店铺自动选好(只读,零积分)
  python3 -m listing.cli classify <csv/json> --store 店 | --title T [--keyword K] --store 店   定产品类型(规则库 0 积分,否则 2 积分/条)
  python3 -m listing.cli rules add "<词>" <类型> --by <谁> | learn <批次> | list              维护产品类型规则库
没给的字段自动生成(类型/SKU/品牌/item_type_keyword/必填属性),写进 <批次>/待校验.csv;有新生成项时 upload 停在建品前。
  python3 -m listing.cli import <csv/json> <批次> [--store 店 --marketplace US]   导入成批次
  python3 -m listing.cli upload <csv/json> <批次> [--store … --channel fake --yes "…"]   导入 + 校验 + 预览 + 确认建品
  python3 -m listing.cli validate|preview|put|readback|writeback|resume|report <批次> [引擎参数…]
validate=local;resume=--resume。引擎参数见 listing/engine/batch.py --help。"""
import argparse
import csv
import datetime
import json
import pathlib
import sys

from listing.engine import batch

ALIAS = {"validate": ["--stage", "local"], "resume": ["--resume"]}


def make_classifier(store=None, marketplace=None, channel=None, budget=None, run_dir=None):
    """→ classifier(inp, facts):按店开通道、判类型;.budget(n) 是预算闸。离线通道不开,判定只查规则库。"""
    from listing.channels import OFFLINE, open_channel, resolve_kind
    from listing.core import classify
    opened = {}

    def channel_of(name):
        if name not in opened:
            kind = resolve_kind(name, channel=channel)[0]
            if run_dir:
                pathlib.Path(run_dir).mkdir(parents=True, exist_ok=True)
            opened[name] = None if kind in OFFLINE else open_channel(name, run_dir=run_dir, channel=channel)
        return opened[name]

    def run(inp, facts):
        name = (inp.get("store") or {}).get("name") or store
        mk = (inp.get("store") or {}).get("marketplace_id") or marketplace
        return classify.classify(channel_of(name), mk, facts, schema_of=lambda pt: schema({"store": {"name": name, "marketplace_id": mk}}, pt))

    def gate(n):
        cost = n * batch.PRICES["classify"]
        print(f"⚠️ 类型判定:{n} 条 × {batch.PRICES['classify']} = 最多 {cost} {batch.PRICES['unit']}(规则库命中不花)", file=sys.stderr)
        return budget is None or cost <= budget

    def schema(inp, pt):
        from listing.producttype import fetch, validate
        mk = inp["store"]["marketplace_id"]
        try:
            return validate.load_schema(pt, mk)
        except FileNotFoundError:
            api = channel_of(inp["store"].get("name") or store)
            if not api:
                return None
            try:
                fetch.fetch(api, pt, mk)
                return validate.load_schema(pt, mk)
            except Exception:  # noqa: BLE001  拉不到就交给 local 阶段按条报
                return None

    run.budget = gate
    run.schema = schema
    return run


def filling(classifier):
    from listing import stores
    from listing.core.contract import MARKETPLACES
    from listing.core.fill import Filler
    f = Filler(classifier, lambda name: stores.view(name) if name else {})
    f.markets = MARKETPLACES
    return f


def drop_yes(rest):
    out, skip = [], False
    for x in rest:
        if skip:
            skip = False
        elif x == "--yes":
            skip = True
        elif not x.startswith("--yes="):
            out.append(x)
    return out


def classified(argv):
    from listing.core import contract
    ap = argparse.ArgumentParser(prog="listing.cli classify")
    ap.add_argument("file", nargs="?")
    ap.add_argument("--title")
    ap.add_argument("--keyword")
    ap.add_argument("--description")
    ap.add_argument("--store", required=True)
    ap.add_argument("--marketplace", default="US")
    ap.add_argument("--channel")
    ap.add_argument("--budget", type=int)
    ap.add_argument("--run-dir", default=f"runs/{datetime.date.today().isoformat()}-类型判定")
    a = ap.parse_args(argv)
    if a.file:
        raw = json.loads(pathlib.Path(a.file).read_text()) if a.file.endswith(".json") else list(csv.DictReader(open(a.file, encoding="utf-8-sig")))
        raw = raw if isinstance(raw, list) else [raw]
        facts = [{"title": r.get("title") or (r.get("content") or {}).get("title"), "keyword": r.get("keyword") or r.get("item_type_keyword"),
                  "description": r.get("description") or (r.get("content") or {}).get("description")} for r in raw]
    elif a.title or a.keyword:
        facts = [{"title": a.title, "keyword": a.keyword, "description": a.description}]
    else:
        ap.error("给文件,或 --title / --keyword")
    mk = contract.MARKETPLACES.get(a.marketplace.upper(), a.marketplace)
    run = make_classifier(a.store, mk, a.channel, a.budget, a.run_dir)
    if not run.budget(len(facts)):
        print("超预算,没跑", file=sys.stderr)
        return 1
    out = [dict(f, **run({"store": {"name": a.store, "marketplace_id": mk}}, f)) for f in facts]
    pathlib.Path(a.run_dir).mkdir(parents=True, exist_ok=True)
    path = pathlib.Path(a.run_dir) / f"classify-{datetime.datetime.now():%H%M%S}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for r in out:
        print(f"{'✅' if r['status'] == 'auto' else '⚠️ 需人选'} {(r.get('title') or r.get('keyword') or '')[:50]} → {r['product_type'] or r['candidates']} "
              f"[{r['confidence']}] {r['reason']}")
        if r.get("item_type_keyword"):
            print(f"   item_type_keyword: {r['item_type_keyword']}")
        if r.get("structure"):
            print(f"   类目: {r['structure']['nodes']};多数竞品填了: {r['structure']['filled_by_most'][:12]}")
    print(f"证据 → {path}")
    return 0 if all(r["status"] == "auto" for r in out) else 3


def rules_cmd(argv):
    from listing.core import classify
    ap = argparse.ArgumentParser(prog="listing.cli rules")
    ap.add_argument("action", choices=["add", "learn", "list"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--by", help="add:谁定的")
    ap.add_argument("--evidence", default="")
    ap.add_argument("--item-type-keyword")
    a = ap.parse_args(argv)
    rules = classify.load_rules()
    if a.action == "list":
        for m in rules["mappings"]:
            print(f"{m['terms']} → {m['product_type']}({m['source']},{m['as_of']})")
        return 0
    if a.action == "learn":
        print(f"记入 {classify.learn_batch(pathlib.Path(a.args[0]), rules)} 条")
        return 0
    if len(a.args) != 2 or not a.by:
        ap.error('rules add "<词>" <类型> --by <谁>')
    print(classify.add_mapping(rules, a.args[0], a.args[1], f"人定:{a.by}", a.evidence, a.item_type_keyword))
    classify.save_rules(rules)
    return 0


def imported(argv, until=None):
    ap = argparse.ArgumentParser(prog="listing.cli import|upload")
    ap.add_argument("file")
    ap.add_argument("batch")
    ap.add_argument("--store")
    ap.add_argument("--marketplace", help="站点码 US/UK/DE… 或 marketplace id")
    a, rest = ap.parse_known_args(argv)
    from listing.core import contract
    peek = argparse.ArgumentParser(add_help=False)
    peek.add_argument("--channel")
    peek.add_argument("--budget", type=int)
    p, _ = peek.parse_known_args(rest)
    classifier = make_classifier(a.store, a.marketplace, p.channel, p.budget, str(pathlib.Path(a.batch) / "runs" / "classify"))
    try:
        ok, bad, fresh = contract.import_batch(a.file, a.batch, a.store, a.marketplace, filling(classifier))
    except ValueError as e:
        print(f"导入失败: {e}", file=sys.stderr)
        return 1
    if not until:
        return 1 if bad else 0
    if bad and not ok:
        return 1
    if fresh and until == "put":
        # 这次新生成了内容,用户还没看过:--yes 不算数,先停在预览
        print("这批有新生成的字段,先校验 待校验.csv,再 listing.cli put <批次> --yes \"<确认语>\"")
        until, rest = "preview", drop_yes(rest)
    return batch.main([a.batch, "--resume", "--until", until, *rest]) or (1 if bad else 0)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["detect"]:
        from listing.channels import detect
        return detect.main(argv[1:])
    if argv[:1] == ["classify"]:
        return classified(argv[1:])
    if argv[:1] == ["rules"]:
        return rules_cmd(argv[1:])
    if len(argv) < 2 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    if argv[0] == "import":
        return imported(argv[1:])
    if argv[0] == "upload":
        rest = argv[1:]
        until = "put"
        if "--until" in rest:
            i = rest.index("--until")
            until = rest[i + 1]
            del rest[i:i + 2]
        return imported(rest, until)
    cmd, batch_dir, rest = argv[0], argv[1], argv[2:]
    flags = ALIAS.get(cmd) or ["--stage", cmd]
    return batch.main([batch_dir, *flags, *rest])


if __name__ == "__main__":
    sys.exit(main())
