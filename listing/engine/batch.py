#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量上架执行引擎:批次目录里的 N 条品按状态机推进,一次人确认建整批。

每条状态:pending → built → validated → previewed → submitted → readback_pending → live | blocked | failed
  xlsx 通道:… → previewed(跳过)→ exported(导出待人传,到此为止)
  状态、原因、每次变迁时间戳(history,可画甘特)落 <批次>/状态.json;每阶段的明细记录(local/preview/put/readback/writeback)照旧保留。
阶段(只动处在入口状态的条目,失败的留在状态.json 里不中止别人):
  build     可选的外部生成模块:输入契约(解析器链;对标目录/LLM 按产品ID+输入哈希缓存;并发 3)。
            已有 Listing 不走它:python3 -m listing.cli import|upload <csv/json> <批次>(core/contract.py)
  local     零积分:缺 schema 自动拉(1 积分/类型)+ 本地校验 + 店铺能力校验(做不到 → blocked,不进预览)
  preview   VALIDATION_PREVIEW 不建品(1/条);同一 payload 已预览过就跳过(不重花);8560 → blocked
  put       真建品(写):必须 --yes "<确认语>" 一次管整批,原样进 confirm-put.txt;逐条串行;
            submitted 之后的条目永不再 PUT;PUT 中断(结果未知)→ readback_pending 回读确认,不重发
  readback  只处理到期的 readback_pending(not_before = PUT+2h,图/FNSKU 异步);引擎不睡觉,调度交给外部定时任务
  writeback 把 live 条目交给结果出口(output.py):默认结果文件。
断点续跑:任何时候杀掉,再跑 --resume(从 local 推到 --until,默认 preview;写阶段仍要 --yes)。
  每次通道调用前记 inflight,续跑时先从 runs/ 留档里捡回已发出请求的回执,不重复花积分、不重复 PUT。
预算闸:每阶段开跑前按 config/price_table.json 打印预计积分,超过 --budget 拒跑。

用法:
  python3 -m listing.engine.batch <批次目录> --stage build|local|preview|put|readback|writeback|report [--only 产品ID…]
  python3 -m listing.engine.batch <批次目录> --resume [--until preview|put|readback|writeback] [--yes "…"]
  可选:--budget N  --workers 3  --include-failed  --force-due  --probe-gtin  --tenant X  --dry-run  --no-catalog  --channel X  --sink X
退出码 0=本阶段全部通过;1=有条目未过;2=写阶段缺确认;3=超预算拒跑。
"""
import argparse
import concurrent.futures as cf
import datetime
import hashlib
import json
import pathlib
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from listing import output, stores as storecap  # noqa: E402
from listing.channels import OFFLINE, ChannelError, open_channel, resolve_kind, summarize_issues  # noqa: E402
from listing.core import classify  # noqa: E402
from listing.producttype.validate import CACHE as PT_CACHE  # noqa: E402
from listing.submit.run import local_check, result  # noqa: E402

STAGES = ["build", "local", "preview", "put", "readback", "writeback", "images"]
STATES = ["pending", "built", "validated", "previewed", "submitted", "readback_pending", "live", "blocked", "failed", "exported"]
TERMINAL = {"live", "blocked", "failed", "exported"}
ENTRY = {"build": {"pending"}, "local": {"built", "validated"}, "preview": {"validated"}, "put": {"previewed"},
         "readback": {"submitted", "readback_pending"}, "writeback": {"live"}, "images": {"live"}}
PRICES = json.loads((ROOT / "listing" / "config" / "price_table.json").read_text())
NOT_INPUT = {"状态.json", "缺项.json", "results.json"}
READBACK_DELAY = datetime.timedelta(hours=2)
READBACK_RETRY = datetime.timedelta(minutes=30)
WORKERS, RETRIES = 3, 2
_LOCK = threading.RLock()


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------- 批次与状态 ----------
def load_batch(batch):
    items = {}
    for f in sorted(batch.glob("*.json")):
        if f.name.endswith(".gen.json") or f.name in NOT_INPUT:
            continue
        d = json.loads(f.read_text())
        if isinstance(d, dict) and d.get("product_id"):
            items[f.stem] = d
    return items


def derive_state(rec, has_input):
    """老状态.json(没有 state 字段)→ 状态机状态。迁移用,有 state 就信它。"""
    if rec.get("state"):
        return rec["state"]
    rb, put, pv, lc = (rec.get(k) for k in ("readback", "put", "preview", "local"))
    if rb and rb.get("ok"):
        return "live"
    if put:
        return "readback_pending" if put.get("ok") else "failed"
    if pv:
        if pv.get("ok"):
            return "previewed"
        return "blocked" if any(str(i.get("code")) == "8560" for i in pv.get("issues") or []) else "failed"
    if lc:
        return "validated" if lc.get("ok") else ("blocked" if lc.get("blocked") else "failed")
    if has_input:
        return "built"
    return "failed" if any(str(g).startswith("生成失败") for g in rec.get("gaps") or []) else "pending"


def load_state(batch, items=None):
    f = batch / "状态.json"
    st = json.loads(f.read_text()) if f.exists() else {"items": {}}
    gf = batch / "缺项.json"
    if gf.exists():
        gj = json.loads(gf.read_text())
        for pid, g in (gj.get("gaps") or {}).items():
            st["items"].setdefault(pid, {})["gaps"] = g
        for pid in gj.get("failed") or []:
            st["items"].setdefault(pid, {})
    for pid in items or {}:
        st["items"].setdefault(pid, {})
    for pid, rec in st["items"].items():
        if "state" not in rec:
            s = derive_state(rec, pid in (items or {}))
            rec["state"] = s
            rec.setdefault("history", []).append({"state": s, "ts": now(), "note": "由旧状态.json 推导"})
            if s == "readback_pending" and not rec.get("not_before"):
                t = datetime.datetime.fromisoformat(rec["put"]["ts"]) if rec.get("put", {}).get("ts") else datetime.datetime.now()
                rec["not_before"] = (t + READBACK_DELAY).isoformat(timespec="seconds")
    return st


def save_state(batch, st):
    with _LOCK:
        st["updated_at"] = now()
        f = batch / "状态.json"
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        tmp.replace(f)


class Run:
    """一次引擎运行:批次、状态、通道。所有状态写都过这里(加锁、即写即落盘)。"""

    def __init__(self, batch, a):
        self.batch, self.a = batch, a
        self.items = load_batch(batch)
        self.st = load_state(batch, self.items)
        self._ch = None

    def rec(self, pid):
        return self.st["items"].setdefault(pid, {"state": "pending", "history": []})

    def stage_rec(self, pid, stage, data):
        with _LOCK:
            self.rec(pid)[stage] = dict(data, ts=now())
            save_state(self.batch, self.st)

    def move(self, pid, state, reason=None, stage=None, **extra):
        with _LOCK:
            r = self.rec(pid)
            r["state"], r["reason"] = state, reason
            r.update(extra)
            if stage:
                r["stage"] = stage
            r.setdefault("history", []).append({"state": state, "ts": now(), **({"stage": stage} if stage else {}),
                                                **({"note": reason} if reason else {})})
            save_state(self.batch, self.st)

    def store(self):
        names = {i["store"]["name"] for i in self.items.values()}
        if len(names) > 1:
            sys.exit(f"一个批次只能一家店,现在有 {names}")
        return names.pop() if names else self.a.store

    def live(self):
        return self.a.channel_kind not in OFFLINE

    def sink(self):
        return self.a.sink or storecap.view(self.store(), self.a.tenant).get("result_sink") or "file"

    def channel(self, pid=None, sub=None):
        """店铺通道(只开一次),按条换留档目录。"""
        with _LOCK:
            if self._ch is None:
                self._ch = open_channel(self.store(), run_dir=None, tenant=self.a.tenant, channel=self.a.channel)
        d = self.batch / "runs" / (pid or "") / (sub or "")
        return self._ch.for_run_dir(d)


# ---------- 公共 ----------
def eligible(items, st, stage, only, include_failed):
    """→ 本阶段要处理的条目。include_failed 带上没走到入口状态的(含 failed/blocked)。"""
    need = ENTRY[stage]
    rank = {s: i for i, s in enumerate(STATES)}
    floor = min(rank[s] for s in need)
    out = []
    for pid in sorted(set(items) | set(st["items"]) | (set(only or []) if stage == "build" else set())):
        if only and pid not in only:
            continue
        rec = st["items"].get(pid, {})
        s = rec.get("state") or derive_state(rec, pid in items)
        if stage != "build" and pid not in items:
            continue
        redo_free = stage == "local" and s in ("failed", "blocked") and rec.get("stage") in (None, "build", "local")
        if s in need or redo_free or (include_failed and (s in ("failed", "blocked") or rank[s] < floor)):
            out.append(pid)
    return out


def table(rows, cols):
    w = [max(len(str(r.get(c, ""))) for r in rows + [{c: c}]) for c in cols]
    lines = [" | ".join(str(c).ljust(w[i]) for i, c in enumerate(cols)), "-+-".join("-" * x for x in w)]
    lines += [" | ".join(str(r.get(c, "")).ljust(w[i]) for i, c in enumerate(cols)) for r in rows]
    return "\n".join(lines)


def blocking_gaps(inp, state_rec):
    """建品前拦住的理由:缺项里的 blocked/必填仍缺、店铺能力不满足。"""
    g = state_rec.get("gaps") or []
    return [x for x in g if x.startswith(("blocked:", "attributes:"))] + \
        ["capability:" + x for x in (state_rec.get("local") or {}).get("blocked") or []]


def summary_rows(items, st, pids):
    rows = []
    for pid in pids:
        inp, s = items.get(pid) or {}, st["items"].get(pid, {})
        o, prov = inp.get("offer", {}), inp.get("provenance") or {}
        rows.append({"产品ID": pid, "状态": s.get("state", ""), "SKU": inp.get("sku", ""), "PT": inp.get("product_type", ""),
                     "估值": sum(1 for k, v in prov.items() if v.get("layer") in ("T3", "T4", "T4d") and k != "product_type"),
                     "拦": "是" if blocking_gaps(inp, s) else "",
                     "售价": "" if not inp else ("skip" if o.get("skip_offer") else f"${o.get('price')}"),
                     "图": "有" if inp.get("images") else "无",
                     "标题": (inp.get("content") or {}).get("title", "")[:60],
                     "preview": s.get("preview", {}).get("status") or "", "issues": len(s.get("preview", {}).get("issues") or []),
                     "put": s.get("put", {}).get("status") or "", "ASIN": s.get("readback", {}).get("asin") or "",
                     "FNSKU": s.get("readback", {}).get("fnsku") or "", "原因": (s.get("reason") or "")[:70]})
    return rows


def payload_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def with_retry(fn, retries=RETRIES):
    """只读调用的瞬时错误退避重试;NOT_FOUND 与 SP-API 明确报错不重试。"""
    for i in range(retries + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if i == retries or "NOT_FOUND" in msg or "SP-API" in msg:
                raise
            time.sleep(2 ** (i + 1))


def budget_gate(a, stage, n_units, unit_key, extra=0):
    if a.channel_kind in PRICES["free_channels"]:
        print(f"{stage}:{n_units} 次,{a.channel_kind} 通道不花积分", file=sys.stderr)
        return True
    cost = n_units * PRICES.get(unit_key, 0) + extra
    print(f"⚠️ {stage}:{n_units} 次 × {PRICES.get(unit_key, 0)} + {extra} = 预计 {cost} {PRICES['unit']}", file=sys.stderr)
    if a.budget is not None and cost > a.budget:
        print(f"⛔ 超预算(--budget {a.budget}),拒跑", file=sys.stderr)
        return False
    return True


def pool(fn, pids, workers):
    if workers <= 1 or len(pids) <= 1:
        return [fn(p) for p in pids]
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, pids))


# ---------- 断点恢复 ----------
def _archived(run_dir, after_n, op):
    if not run_dir.exists():
        return None
    for f in sorted(run_dir.glob(f"*-{op}.json")):
        try:
            n = int(f.name.split("-", 1)[0])
        except ValueError:
            continue
        if n > after_n:
            return json.loads(f.read_text()).get("response")
    return None


def recover(run):
    """上次被杀时还在飞的调用:从 runs/ 留档捡回执;捡不到的 PUT 一律转回读确认,绝不重发。"""
    for pid, rec in list(run.st["items"].items()):
        inf = rec.get("inflight")
        if not inf:
            continue
        resp = _archived(run.batch / "runs" / pid, inf["n"], inf["op"])
        with _LOCK:
            rec.pop("inflight", None)
        if inf["stage"] == "preview":
            if resp is not None:
                apply_preview(run, pid, resp, inf.get("hash"), recovered=True)
            else:
                run.move(pid, "validated", "上次预览中断且无回执 → 退回 validated 重预览", "preview")
        elif inf["stage"] == "put":
            if resp is not None:
                apply_put(run, pid, resp, inf.get("confirm"), recovered=True)
            else:
                run.move(pid, "readback_pending", "上次 PUT 中断、结果未知 → 回读确认,不重 PUT", "put",
                         not_before=now(), put_unknown=True)
        print(f"↺ {pid} 从中断恢复({inf['stage']}):{run.rec(pid)['state']}")


# ---------- 各阶段 ----------
def stage_build(run, pids):
    print("本仓只管上传,不生成文案:把写好的 Listing 用 listing.cli upload <csv/json> <批次> 导入")
    return 1


def stage_local(run, pids):
    need = sorted({(run.items[p]["product_type"], run.items[p]["store"]["marketplace_id"]) for p in pids
                   if not (PT_CACHE / run.items[p]["store"]["marketplace_id"] / f"{run.items[p]['product_type']}.json").exists()})
    no_schema = {}
    if need and run.live():
        if not budget_gate(run.a, "local(拉 schema)", len(need), "schema"):
            return None
        from listing.producttype.fetch import fetch
        for pt, mk in need:
            try:
                meta = with_retry(lambda: fetch(run.channel(sub="producttype"), pt, mk))
                print(f"  缓存 {pt}@{mk} v{meta['version']}", file=sys.stderr)
            except Exception as e:  # noqa: BLE001  一个类型拉不到不连累别的类型
                no_schema[pt] = str(e)[:200]
    fails = 0
    for pid in pids:
        inp = run.items[pid]
        run_dir = run.batch / "runs" / pid
        run_dir.mkdir(parents=True, exist_ok=True)
        dropped, cap, verdicts = [], [], []
        try:
            if inp["product_type"] in no_schema:
                raise RuntimeError(f"拉不到产品类型 {inp['product_type']} 的 schema: {no_schema[inp['product_type']]}")
            payload, errs = local_check(inp, dropped, require_schema=run.live())
            (run_dir / f"payload-{inp['sku']}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
            verdicts = storecap.checks(inp, run.a.tenant, run.a.probe_gtin)
            cap = [f"{c['check']}:{c['reason']}" for c in verdicts if c["verdict"] == storecap.BLOCK]
        except Exception as e:  # noqa: BLE001
            errs = [{"path": "<root>", "message": str(e)[:300]}]
        gaps_block = [x for x in (run.rec(pid).get("gaps") or []) if x.startswith(("blocked:", "attributes:"))]
        ok = not errs and not cap and not gaps_block
        run.stage_rec(pid, "local", {"ok": ok, "errors": errs, "dropped": dropped, "blocked": cap + gaps_block, "checks": verdicts})
        for c in verdicts:
            if c["verdict"] in (storecap.WARN, storecap.SKIP):
                print(f"  ⓘ {pid} {c['check']}: {c['reason']}")
        if dropped:
            print(f"  ⓘ {pid} 产品类型 {inp['product_type']} 不收、已剪掉的输入: {', '.join(dropped)}")
        if run.live():
            note = classify.itk_note(inp)
            if note:
                print(f"  ⓘ {pid} {note}")
        if errs:
            run.move(pid, "failed", "本地校验: " + "; ".join(e["message"] for e in errs[:3]), "local")
            print(f"✗ {pid}: " + "; ".join(e["message"] for e in errs[:4]))
        elif cap or gaps_block:
            run.move(pid, "blocked", "; ".join(cap + gaps_block)[:300], "local")
            for c in cap + gaps_block:
                print(f"⛔ {pid} 拦在预览前(零积分): {c}")
        else:
            run.move(pid, "validated", None, "local")
        fails += 0 if ok else 1
    print(table(summary_rows(run.items, run.st, pids), ["产品ID", "状态", "SKU", "PT", "售价", "图", "估值", "拦", "标题"]))
    return fails


def apply_preview(run, pid, resp, h, recovered=False):
    inp = run.items[pid]
    status, issues = summarize_issues(resp)
    ok = status == "ACCEPTED" or not any(i["severity"] == "ERROR" for i in issues)
    learnt = storecap.learn_from_preview(inp, status, issues, run.a.tenant)
    run.stage_rec(pid, "preview", {"ok": ok, "status": status, "issues": issues, "payload_hash": h,
                                   **({"learned": learnt} if learnt else {}), **({"recovered": True} if recovered else {})})
    if ok:
        run.move(pid, "previewed", None, "preview")
    elif any(str(i.get("code")) == "8560" for i in issues):
        run.move(pid, "blocked", "需豁免/UPC:预览 8560(该品牌在此产品类型下没有 GTIN 豁免)", "preview")
    else:
        run.move(pid, "failed", "预览 ERROR: " + "; ".join(f"[{i['code']}] {i['message'][:80]}" for i in issues
                                                          if i["severity"] == "ERROR")[:300], "preview")
    return ok


def stage_preview(run, pids):
    if not run.live():
        for pid in pids:
            run.move(pid, "previewed", "xlsx 通道没有预览接口,跳过(上传后以后台报错为准)", "preview")
        print(f"xlsx 通道:{len(pids)} 条跳过预览")
        return 0
    todo = []
    for pid in pids:
        payload, _ = local_check(run.items[pid])
        h = payload_hash(payload)
        pv = run.rec(pid).get("preview") or {}
        if pv.get("ok") and pv.get("payload_hash") == h:
            run.move(pid, "previewed", "同一 payload 已预览过,不重花", "preview")
            continue
        todo.append((pid, payload, h))
    if not todo:
        return 0
    if not budget_gate(run.a, "preview", len(todo), "preview"):
        return None

    def one(t):
        pid, payload, h = t
        inp = run.items[pid]
        ch = run.channel(pid)
        with _LOCK:
            run.rec(pid)["inflight"] = {"stage": "preview", "op": "putListingsItem-preview", "n": ch.archive_count(), "hash": h, "ts": now()}
            save_state(run.batch, run.st)
        try:
            resp = with_retry(lambda: ch.preview_listing(inp["sku"], inp["store"]["marketplace_id"], payload))
        except Exception as e:  # noqa: BLE001
            resp = {"status": "EXC", "issues": [{"severity": "ERROR", "code": "EXC", "message": str(e)[:300]}]}
        with _LOCK:
            run.rec(pid).pop("inflight", None)
        ok = apply_preview(run, pid, resp, h)
        if not ok:
            for i in run.rec(pid)["preview"]["issues"]:
                if i["severity"] == "ERROR":
                    print(f"✗ {pid} [{i['code']}] {i.get('attrs')} {i['message'][:160]}")
        return ok

    res = pool(one, todo, run.a.workers)
    print(table(summary_rows(run.items, run.st, [t[0] for t in todo]), ["产品ID", "状态", "SKU", "PT", "售价", "估值", "preview", "issues", "标题"]))
    return sum(1 for r in res if not r)


def apply_put(run, pid, resp, confirm, recovered=False):
    status, issues = summarize_issues(resp)
    run.stage_rec(pid, "put", {"ok": status == "ACCEPTED", "status": status, "issues": issues,
                               "submission_id": resp.get("submissionId"), "confirm": confirm,
                               **({"recovered": True} if recovered else {})})
    if status == "ACCEPTED":
        run.move(pid, "submitted", None, "put")
        nb = (datetime.datetime.now() + READBACK_DELAY).isoformat(timespec="seconds")
        run.move(pid, "readback_pending", f"等异步落地(图/FNSKU),{nb} 后回读", "put", not_before=nb)
        return True
    run.move(pid, "failed", "PUT 未受理: " + "; ".join(f"[{i['code']}] {i['message'][:80]}" for i in issues)[:300], "put")
    return False


def stage_put(run, pids):
    from listing.core import sku as sku_rule
    rule = storecap.view(run.store(), run.a.tenant).get("sku_rule")
    why = {p: blocking_gaps(run.items[p], run.rec(p)) + ([f"sku:{run.items[p]['sku']} {sku_rule.check(run.items[p]['sku'], rule)}"]
                                                         if sku_rule.check(run.items[p]["sku"], rule) else []) for p in pids}
    blocked = [p for p in pids if why[p]]
    for p in blocked:
        print(f"⛔ {p} 拦在建品前: " + " | ".join(why[p]))
    pids = [p for p in pids if p not in blocked]
    print(table(summary_rows(run.items, run.st, pids), ["产品ID", "SKU", "PT", "售价", "图", "估值", "preview", "issues", "标题"]))
    if not pids:
        return 1
    if not run.channel().tested:
        print(f"⚠️ 通道 {run.channel().name} 未实测,没在真店铺跑通过;先拿一条可逆测试品走完再上批量。", file=sys.stderr)
    if not run.a.yes:
        what = "导出 xlsx 待人工上传" if not run.live() else "真建品(写操作)"
        print(f"\n以上 {len(pids)} 条将在「{run.store()}」{what}。确认后重跑并带 --yes \"<确认语>\"。", file=sys.stderr)
        return 2
    if run.live() and not budget_gate(run.a, "put", len(pids), "put"):
        return None
    with (run.batch / "confirm-put.txt").open("a") as f:   # 追加:每次确认都留,不覆盖上一次
        f.write(f"{now()} store={run.store()} channel={run.a.channel_kind} n={len(pids)} 确认语: {run.a.yes}\n" + "\n".join(pids) + "\n")
    if not run.live():
        out = run.batch / f"flatfile-{datetime.date.today().isoformat()}.xlsx"
        run.channel().export([run.items[p] for p in pids], out)
        for pid in pids:
            run.stage_rec(pid, "put", {"ok": True, "status": "EXPORTED", "issues": [], "confirm": run.a.yes, "file": str(out)})
            run.move(pid, "exported", f"已导出 {out.name};对齐后台最新类目模板列后人工上传", "put")
        print(f"已导出 {out}({len(pids)} 条);上传前从 Seller Central 下最新类目模板核对列名")
        return 0
    fails = 0
    for pid in pids:   # 写操作串行
        inp = run.items[pid]
        if run.rec(pid).get("state") != "previewed":
            continue
        payload, _ = local_check(inp)
        ch = run.channel(pid)
        with _LOCK:
            run.rec(pid)["inflight"] = {"stage": "put", "op": "putListingsItem", "n": ch.archive_count(), "confirm": run.a.yes, "ts": now()}
            save_state(run.batch, run.st)
        try:
            resp = ch.put_listing(inp["sku"], inp["store"]["marketplace_id"], payload, confirm=True)
        except Exception as e:  # noqa: BLE001  结果未知:不重发,交回读确认
            with _LOCK:
                run.rec(pid).pop("inflight", None)
            run.stage_rec(pid, "put", {"ok": False, "status": "EXC", "issues": [{"severity": "ERROR", "code": "EXC", "message": str(e)[:300]}],
                                       "confirm": run.a.yes})
            run.move(pid, "readback_pending", f"PUT 异常、结果未知({str(e)[:80]})→ 回读确认,不重 PUT", "put",
                     not_before=now(), put_unknown=True)
            fails += 1
            print(f"? {pid} PUT 异常,转回读确认: {e}")
            continue
        with _LOCK:
            run.rec(pid).pop("inflight", None)
        ok = apply_put(run, pid, resp, run.a.yes)
        fails += 0 if ok else 1
        print(("✓" if ok else "✗") + f" {pid} {inp['sku']} {run.rec(pid).get('put', {}).get('status')}")
    return fails


def stage_readback(run, pids):
    due = [p for p in pids if run.a.force_due or not run.rec(p).get("not_before") or run.rec(p)["not_before"] <= now()]
    for p in set(pids) - set(due):
        print(f"… {p} 未到回读时间(not_before={run.rec(p)['not_before']}),跳过;--force-due 可强读")
    if not due:
        return 0
    if not budget_gate(run.a, "readback", len(due), "readback"):
        return None

    def one(pid):
        inp = run.items[pid]
        mk, sku = inp["store"]["marketplace_id"], inp["sku"]
        ch = run.channel(pid)
        rec = {"ok": False, "asin": None, "listing_status": [], "fnsku": None, "main_image": None, "issues": [], "pending": []}
        not_found = False
        try:
            resp = with_retry(lambda: ch.get_listing(sku, mk))
            summ = (resp.get("summaries") or [{}])[0]
            rec.update(asin=summ.get("asin"), listing_status=summ.get("status") or [],
                       main_image=(summ.get("mainImage") or {}).get("link"), fnsku=summ.get("fnSku"))
            if summ.get("productType") and summ["productType"] != inp["product_type"]:
                rec["pt_amazon"] = summ["productType"]   # 18367:亚马逊改了产品类型,下次 build 以它为准
            _, rec["issues"] = summarize_issues(resp)
            try:
                inv = with_retry(lambda: ch.get_inventory_summaries(sku, mk))
                hit = [x for x in (inv.get("payload") or {}).get("inventorySummaries") or [] if x.get("sellerSku") == sku]
                if hit and hit[0].get("fnSku"):
                    if rec["fnsku"] and rec["fnsku"] != hit[0]["fnSku"]:
                        rec["issues"].append({"severity": "WARNING", "code": "FNSKU_MISMATCH", "message": f"{rec['fnsku']} vs {hit[0]['fnSku']}"})
                    rec["fnsku"] = rec["fnsku"] or hit[0]["fnSku"]
            except ChannelError as e:
                rec["issues"].append({"severity": "WARNING", "code": "INV", "message": str(e)[:200]})
            if not rec["asin"]:
                rec["pending"].append("ASIN")
            if inp.get("offer", {}).get("fulfillment_channel_code") == "AMAZON_NA" and not rec["fnsku"]:
                rec["pending"].append("FNSKU")
            if inp.get("images") and not rec["main_image"]:
                rec["pending"].append("主图")
            rec["ok"] = bool(rec["asin"]) and not rec["pending"]
            r = result(inp, "get", ch.run_dir, ok=bool(summ), issues=rec["issues"], asin=rec["asin"],
                       listing_status=rec["listing_status"])
            (ch.run_dir / f"result-get-{sku}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1))
        except Exception as e:  # noqa: BLE001
            rec["issues"].append({"severity": "ERROR", "code": "EXC", "message": str(e)[:300]})
            not_found = "NOT_FOUND" in str(e)
        run.stage_rec(pid, "readback", rec)
        if rec["ok"]:
            run.move(pid, "live", None, "readback", put_unknown=False)
        elif not_found and run.rec(pid).get("put_unknown"):
            run.move(pid, "previewed", "回读确认上次中断的 PUT 没落地 → 退回 previewed,可再 PUT(仍需 --yes)", "readback",
                     put_unknown=False)
        elif not_found:
            run.move(pid, "failed", "回读 NOT_FOUND:PUT 没有落地", "readback")
        else:
            nb = (datetime.datetime.now() + READBACK_RETRY).isoformat(timespec="seconds")
            run.move(pid, "readback_pending", f"未落地 {rec['pending']},{nb} 后再读", "readback", not_before=nb)
        print(("✓" if rec["ok"] else "…") + f" {pid} {sku} ASIN={rec['asin']} {rec['listing_status']} FNSKU={rec['fnsku']} 待={rec['pending']}")
        return rec["ok"]

    res = pool(one, due, run.a.workers)
    return sum(1 for r in res if not r)


def stage_writeback(run, pids):
    pids = [p for p in pids if not (run.rec(p).get("writeback") or {}).get("ok") or (run.rec(p)["writeback"].get("dry_run") and not run.a.dry_run)]
    rows, miss = [], []
    for pid in pids:
        inp = run.items[pid]
        rf = run.batch / "runs" / pid / f"result-get-{inp['sku']}.json"
        if not rf.exists():
            miss.append(pid)
            continue
        rb = run.rec(pid).get("readback", {})
        rows.append({"pid": pid, "input": inp, "input_path": str(run.batch / f"{pid}.json"), "result": json.loads(rf.read_text()),
                     "fnsku": rb.get("fnsku"), "readback": rb})
    n, skipped = output.open_sink(run.sink()).write(rows, dry_run=run.a.dry_run)
    miss += skipped
    for row in rows:
        if row["pid"] not in skipped:
            run.stage_rec(row["pid"], "writeback", {"ok": True, "dry_run": run.a.dry_run, "sink": run.sink()})
    for pid in miss:
        print(f"✗ {pid}: 不在结果出口({run.sink()})或没有回读结果,跳过")
    print(f"{'空跑' if run.a.dry_run else '已写'} {n} 条 → {run.sink()}")
    return len(miss)


def stage_images(run, pids):
    """已建品补图(patch,写):只动输入里有图、且这张图还没更新过的条目。AI 临时图拒绝库存>0。"""
    todo = []
    for pid in pids:
        inp = run.items[pid]
        main = (inp.get("images") or {}).get("main")
        if not main or (run.rec(pid).get("images") or {}).get("main") == main:
            continue
        iss = [x for x in storecap.capability_issues(inp, run.a.tenant) if x.startswith("image:")]
        if iss:
            print(f"⛔ {pid} {iss[0]}")
            continue
        todo.append(pid)
    if not todo:
        print("没有待更新图片的条目")
        return 0
    print(table([{"产品ID": p, "SKU": run.items[p]["sku"], "图": run.items[p]["images"]["main"][-48:],
                  "临时": "AI" if run.items[p]["images"].get("ai_temporary") else ""} for p in todo], ["产品ID", "SKU", "临时", "图"]))
    if not run.a.yes:
        print(f"\n以上 {len(todo)} 条将更新店铺图片(写操作)。确认后重跑并带 --yes \"<确认语>\"。", file=sys.stderr)
        return 2
    if not budget_gate(run.a, "images", len(todo), "put"):
        return None
    with (run.batch / "confirm-put.txt").open("a") as f:
        f.write(f"{now()} store={run.store()} n={len(todo)} 更新图片 确认语: {run.a.yes}\n" + "\n".join(todo) + "\n")
    fails = 0
    for pid in todo:   # 写操作串行
        inp = run.items[pid]
        mk = inp["store"]["marketplace_id"]
        pt = (run.rec(pid).get("readback") or {}).get("pt_amazon") or inp["product_type"]
        patches = [{"op": "replace", "path": "/attributes/main_product_image_locator",
                    "value": [{"media_location": inp["images"]["main"], "marketplace_id": mk}]}]
        try:
            resp = run.channel(pid).patch_listing(inp["sku"], mk, pt, patches, confirm=True)
            status, issues = summarize_issues(resp)
        except Exception as e:  # noqa: BLE001
            status, issues = "EXC", [{"severity": "ERROR", "code": "EXC", "message": str(e)[:300]}]
        ok = status == "ACCEPTED"
        run.stage_rec(pid, "images", {"ok": ok, "status": status, "issues": issues, "confirm": run.a.yes,
                                      **({"main": inp["images"]["main"]} if ok else {})})
        if ok:
            nb = (datetime.datetime.now() + READBACK_DELAY).isoformat(timespec="seconds")
            with _LOCK:
                run.rec(pid).pop("writeback", None)   # 回读后刷新结果
            run.move(pid, "readback_pending", f"图片已提交,{nb} 后回读", "images", not_before=nb)
        fails += 0 if ok else 1
        print(("✓" if ok else "✗") + f" {pid} {inp['sku']} {status}")
    return fails


def report(run):
    rows = summary_rows(run.items, run.st, sorted(run.st["items"]))
    print(table(rows, ["产品ID", "状态", "PT", "preview", "put", "ASIN", "FNSKU", "原因"]))
    cnt = {}
    for r in rows:
        cnt[r["状态"]] = cnt.get(r["状态"], 0) + 1
    print("状态分布:", cnt)
    for pid, rec in sorted(run.st["items"].items()):
        rows_ck = [c for c in (rec.get("local") or {}).get("checks") or [] if c["verdict"] != storecap.PASS]
        if rows_ck:
            print(f"  {pid} 校验: " + "; ".join(f"[{c['verdict']}] {c['check']}: {c['reason']}" for c in rows_ck))
    temp = [p for p, i in run.items.items() if (i.get("images") or {}).get("ai_temporary")]
    if temp:
        print(f"⚠️ AI 临时图 {len(temp)} 条(不得开售,实拍必换):", ", ".join(temp))
    for pid, rec in sorted(run.st["items"].items()):   # 甘特:每条每次变迁的时间
        h = rec.get("history") or []
        if h:
            print(f"  {pid}: " + " → ".join(f"{x['state']}@{x['ts'][5:16]}" for x in h[-8:]))
    return 0


RUNNERS = {"build": stage_build, "local": stage_local, "preview": stage_preview, "put": stage_put,
           "readback": stage_readback, "writeback": stage_writeback, "images": stage_images}


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch_dir")
    ap.add_argument("--stage", choices=STAGES + ["report"])
    ap.add_argument("--resume", action="store_true", help="从各条当前状态往后推到 --until")
    ap.add_argument("--until", choices=STAGES[1:-1], default="preview")
    ap.add_argument("--yes", default=None, help="put 阶段:确认语,一次管整批,原样进留档")
    ap.add_argument("--dry-run", action="store_true", help="writeback 空跑")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--include-failed", action="store_true", help="没走到入口状态的(含 failed/blocked)也带上")
    ap.add_argument("--force-due", action="store_true", help="readback 不等 not_before")
    ap.add_argument("--budget", type=float, help="本阶段预计积分超过它就拒跑")
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--tenant")
    ap.add_argument("--channel", choices=["ziniao", "spapi_direct", "flatfile", "fake"], help="显式选通道;不给就按店铺能力自动选")
    ap.add_argument("--sink", help="writeback 的结果出口(file|包.模块:类);不给就看店铺 result_sink,再不然 file")
    ap.add_argument("--probe-gtin", action="store_true", help="豁免未知的产品类型也放进预览(各花 1 积分试)")
    ap.add_argument("--store", help="新批次的店铺")
    ap.add_argument("--no-catalog", action="store_true", help="build 不调通道(只用缓存与留档)")
    ap.add_argument("--refill", action="store_true", help="build 复用 .gen.json 的文案与对标目录")
    ap.add_argument("--product-type")
    ap.add_argument("--skip-offer", action="store_true")
    ap.add_argument("--images-json")
    ap.add_argument("--package-json")
    ap.set_defaults(channel_kind=None)
    a = ap.parse_args(argv)
    if not a.stage and not a.resume:
        ap.error("要么 --stage,要么 --resume")
    return a


def main(argv=None):
    a = parse(argv)
    batch = pathlib.Path(a.batch_dir)
    if a.stage == "build":
        batch.mkdir(parents=True, exist_ok=True)
    run = Run(batch, a)
    if not run.items and a.stage not in ("build", "report") and not a.resume:
        print(f"{batch} 里没有输入(先 python3 -m listing.cli import,或 --stage build)")
        return 1
    if a.stage != "report" and a.stage != "build" and run.items:
        a.channel_kind, how = resolve_kind(run.store(), storecap.view(run.store(), a.tenant), a.tenant, a.channel)
        print(f"通道: {a.channel_kind}({how})")
    recover(run)
    save_state(batch, run.st)
    if a.stage == "report":
        return report(run)
    stages = STAGES[1:STAGES.index(a.until) + 1] if a.resume else [a.stage]
    if a.resume and any(r.get("state") == "pending" for r in run.st["items"].values()):
        stages = ["build"] + stages
    rc = run_stages(run, a, stages)
    output.write_results(batch, run.items, run.st)
    return rc


def run_stages(run, a, stages):
    rc = 0
    for stg in stages:
        if a.refill and stg == "build":   # 重跑链:已进店铺的(submitted 之后)永不重建
            pids = [p for p in sorted(set(run.items) | set(a.only or [])) if (not a.only or p in a.only)
                    and run.rec(p).get("state") not in ("submitted", "readback_pending", "live")]
        else:
            pids = eligible(run.items, run.st, stg, a.only, a.include_failed)
        if not pids:
            print(f"[{stg}] 没有处在入口状态 {sorted(ENTRY[stg])} 的条目")
            if not a.resume:
                return 1
            continue
        print(f"[{stg}] {len(pids)} 条")
        r = RUNNERS[stg](run, pids)
        if r is None:
            return 3
        if r == 2 and stg in ("put", "images"):
            return 2
        rc = rc or (1 if r else 0)
    return rc


if __name__ == "__main__":
    sys.exit(main())
