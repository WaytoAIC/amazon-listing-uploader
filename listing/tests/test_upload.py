# -*- coding: utf-8 -*-
"""上传模块独立(零积分,假通道/模拟 HTTP):CSV→校验→预览→确认→建品→回读;通道探测;店铺校验;结果出口;直连。"""
import csv
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.error

import jsonschema
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from listing import cli, output, stores  # noqa: E402
from listing.channels import ChannelError, detect, open_channel, resolve_kind  # noqa: E402
from listing.channels import spapi_direct as direct  # noqa: E402
from listing.channels import ziniao  # noqa: E402
from listing.core import contract, sku  # noqa: E402

SAMPLE = ROOT / "listing/fixtures/sample_upload.csv"
MK = "ATVPDKIKX0DER"
RESULT_SCHEMA = json.loads((ROOT / "listing/schema/listing_result.json").read_text())
PROBE_NONE = {"ziniao": {"available": False, "tested": True, "note": "没装", "stores": {}},
              "spapi_direct": {"available": False, "tested": False, "note": "没配", "stores": {}},
              "flatfile": {"available": True, "tested": True, "note": "", "stores": {}},
              "fake": {"available": True, "tested": True, "note": "", "stores": {}}}


@pytest.fixture
def env(monkeypatch, tmp_path):
    """全新用户:没有任何店铺配置/学习记录/探测记录,走假通道。"""
    monkeypatch.setenv("LISTING_CONFIG", str(tmp_path / "cfg"))
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    monkeypatch.setenv("LISTING_FAKE_STATE", str(tmp_path / "fake.json"))
    return tmp_path


def _states(b):
    return {p: r["state"] for p, r in json.loads((b / "状态.json").read_text())["items"].items()}


def _ops(tmp_path, op):
    return [c["sku"] for c in json.loads((tmp_path / "fake.json").read_text())["calls"] if c["op"] == op]


def _sample_rows():
    return list(csv.DictReader(SAMPLE.open(encoding="utf-8")))


def _write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


# ---------- 完成标准:CSV 全流程 ----------
def test_sample_csv_has_no_business_data():
    text = SAMPLE.read_text()
    for word in ("my-store",):
        assert word not in text


def test_csv_full_flow_on_fake(env):
    b = env / "批次"
    assert cli.main(["upload", str(SAMPLE), str(b)]) == 2                      # 校验+预览过了,停在等确认
    assert set(_states(b).values()) == {"previewed"}
    assert not _ops(env, "putListingsItem")                                    # 没有确认语,一条都不发
    assert len(_ops(env, "putListingsItem-preview")) == 2
    assert cli.main(["put", str(b), "--yes", "测试确认 11-04"]) == 0
    assert "测试确认 11-04" in (b / "confirm-put.txt").read_text()               # 确认语原样留档
    assert cli.main(["readback", str(b), "--force-due"]) == 0
    assert cli.main(["writeback", str(b)]) == 0
    assert set(_states(b).values()) == {"live"}
    assert sorted(_ops(env, "putListingsItem")) == ["US-SPR-2P-D001", "US-SPR-4P-D002"]
    res = json.loads((b / "results.json").read_text())
    assert len(res) == 2
    for r in res:
        jsonschema.validate(r, RESULT_SCHEMA)
        assert r["asin"].startswith("B0F") and r["state"] == "live"
    rows = list(csv.DictReader(io.StringIO((b / "results.csv").read_text(encoding="utf-8-sig"))))
    assert rows[0]["product_id"] == "DEMO-0001" and rows[0]["listing_status"] == "DISCOVERABLE"


def test_upload_twice_with_yes_does_not_redo_preview(env):
    b = env / "b"
    assert cli.main(["upload", str(SAMPLE), str(b)]) == 2
    assert cli.main(["upload", str(SAMPLE), str(b), "--yes", "确认"]) == 0
    assert len(_ops(env, "putListingsItem-preview")) == 2 and len(_ops(env, "putListingsItem")) == 2


def test_chain_runs_without_scripts_data_or_generator(tmp_path):
    """把 listing/ 单独拷出去(没有 scripts/、data/、生成链):上传全流程照跑,生成模块一个都没加载。"""
    pkg = tmp_path / "listing"

    def ignore(d, names):
        drop = {"batches", "__pycache__", "tests"}
        keep = [n for n in names if n in drop]
        if pathlib.Path(d).name == "ATVPDKIKX0DER":
            keep += [n for n in names if not n.startswith("SPRAY_BOTTLE")]
        return keep

    shutil.copytree(ROOT / "listing", pkg, ignore=ignore)
    (tmp_path / "config").mkdir()
    probe = ("import sys, runpy\n"
             "sys.argv=['cli']+sys.argv[1:]\n"
             "from listing import cli\n"
             "rc=cli.main()\n"
             "bad=[m for m in sys.modules if m in ('internal_writer',) or m.startswith(('listing.core.resolve','listing.content'))]\n"
             "assert not bad, bad\n"
             "sys.exit(rc)\n")
    e = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "LISTING_CHANNEL")}
    e.update(LISTING_CONFIG=str(tmp_path / "config"), LISTING_FAKE_STATE=str(tmp_path / "fake.json"))

    def run(*args):
        return subprocess.run([sys.executable, "-c", probe, *args], cwd=tmp_path, env=e, capture_output=True, text=True, timeout=60)

    b = str(tmp_path / "b")
    r = run("upload", str(SAMPLE), b, "--channel", "fake", "--yes", "确认")
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("readback", b, "--channel", "fake", "--force-due")
    assert r.returncode == 0, r.stdout + r.stderr
    r = run("writeback", b, "--channel", "fake")
    assert r.returncode == 0, r.stdout + r.stderr
    assert set(_states(pathlib.Path(b)).values()) == {"live"}
    assert not (tmp_path / "scripts").exists() and not (tmp_path / "data").exists()
    r = run("build", b, "--only", "X", "--no-catalog")
    assert r.returncode == 1 and "不生成文案" in r.stdout



def test_csv_raw_attributes_bool_price_and_default_store(tmp_path):
    rows = [{"sku": "A-1", "product_type": "SPRAY_BOTTLE", "brand": "B", "item_type_keyword": "k", "title": "T", "bullet1": "x",
             "description": "d", "gtin_exemption": "是", "price": "9.99", "raw_attributes": '{"closure": [{"type": "cap"}]}'}]
    (_, inp, errs), = contract.from_csv(_write_csv(tmp_path / "a.csv", rows), store="店", marketplace="UK")
    assert errs == [] and inp["product_id"] == "A-1" and inp["store"]["marketplace_id"] == "A1F83G8C2ARO7P"
    assert inp["identity"]["gtin_exemption"] is True and inp["offer"]["price"] == 9.99
    assert inp["raw_attributes"]["closure"] == [{"type": "cap"}]


def test_csv_gbk_from_excel(tmp_path):
    p = tmp_path / "g.csv"
    p.write_bytes("sku,store,marketplace,product_type,brand,item_type_keyword,title,bullet1,description\nA-1,中文店,US,KITCHEN,B,k,T,x,d\n".encode("gbk"))
    assert contract.from_csv(p)[0][1]["store"]["name"] == "中文店"


def test_csv_unknown_column_refused(tmp_path):
    rows = [dict(_sample_rows()[0], titel="typo")]
    with pytest.raises(ValueError, match="titel"):
        contract.from_csv(_write_csv(tmp_path / "a.csv", rows))


def test_bad_rows_recorded_good_rows_continue(env):
    good, bad, dup = _sample_rows()[0], dict(_sample_rows()[1], title=""), dict(_sample_rows()[0], product_id="DEMO-0003")
    p = _write_csv(env / "a.csv", [good, bad, dup])
    b = env / "b"
    assert cli.main(["import", str(p), str(b)]) == 1
    rec = json.loads((b / "状态.json").read_text())["items"]
    assert rec["DEMO-0001"]["state"] == "built"
    assert rec["DEMO-0002"]["state"] == "failed" and "title" in rec["DEMO-0002"]["reason"]
    assert rec["DEMO-0003"]["state"] == "failed" and "重复" in rec["DEMO-0003"]["reason"]
    assert sorted(f.name for f in b.glob("DEMO*.json")) == ["DEMO-0001.json"]
    assert cli.main(["report", str(b)]) == 0


def test_one_store_per_batch(env):
    rows = _sample_rows()
    rows[1]["store"] = "别的店"
    with pytest.raises(ValueError, match="一家店"):
        contract.import_batch(_write_csv(env / "a.csv", rows), env / "b")


def test_reimport_never_touches_submitted(env):
    b = env / "b"
    assert cli.main(["upload", str(SAMPLE), str(b), "--yes", "确认"]) == 0
    rows = _sample_rows()
    rows[0]["title"] = "改了标题"
    assert cli.main(["import", str(_write_csv(env / "a.csv", rows)), str(b)]) == 0
    assert "改了标题" not in (b / "DEMO-0001.json").read_text()
    assert set(_states(b).values()) == {"readback_pending"}


def test_json_input_and_arbitrary_product_id(env):
    inp = contract.from_csv(SAMPLE)[0][1]
    inp["product_id"] = "my.item-1"
    p = env / "a.json"
    p.write_text(json.dumps([inp], ensure_ascii=False))
    b = env / "b"
    assert cli.main(["import", str(p), str(b)]) == 0
    assert cli.main(["validate", str(b)]) == 0
    assert _states(b) == {"my.item-1": "validated"}


def test_unsafe_product_id_refused():
    inp = contract.from_csv(SAMPLE)[0][1]
    assert any("product_id" in e for e in contract.validate_input(dict(inp, product_id="../evil")))


def test_unknown_product_type_fails_that_item_only(env):
    rows = _sample_rows()
    rows[1]["product_type"] = "ZZ_NOT_CACHED"
    b = env / "b"
    assert cli.main(["import", str(_write_csv(env / "a.csv", rows)), str(b)]) == 0
    assert cli.main(["validate", str(b)]) == 1
    st = _states(b)
    assert st["DEMO-0001"] == "validated" and st["DEMO-0002"] == "failed"


# ---------- 店铺校验 ----------
def _demo_inp():
    return contract.from_csv(SAMPLE)[0][1]


def _verdicts(inp, **k):
    return {c["check"]: c for c in stores.checks(inp, **k)}


def test_new_user_no_config_passes_with_reasons(env):
    v = _verdicts(_demo_inp())
    assert stores.load() == {} and stores.capability_issues(_demo_inp()) == []
    assert v["store"]["verdict"] == "warn" and v["brand"]["verdict"] == "skip"
    assert v["gtin"]["verdict"] == "pass" and v["image"]["verdict"] == "pass" and v["sku"]["verdict"] == "pass"
    assert all(c["reason"] for c in v.values())


def _write_stores(env, **cfg):
    (env / "cfg").mkdir(exist_ok=True)
    (env / "cfg" / "stores.json").write_text(json.dumps({"Demo Store": cfg}, ensure_ascii=False))


def test_configured_store_blocks_with_reason(env):
    _write_stores(env, marketplace_id="A1F83G8C2ARO7P", brands=["Other"], fulfillment=["DEFAULT"])
    inp = dict(_demo_inp(), offer={"price": 9.0, "fulfillment_channel_code": "AMAZON_NA"})
    tags = {x.split(":")[0] for x in stores.capability_issues(inp)}
    assert tags == {"brand", "marketplace", "fulfillment"}


def test_ai_temp_with_stock_and_no_image(env):
    inp = _demo_inp()
    bad = dict(inp, images=dict(inp["images"], ai_temporary=True), offer={"price": 9.0, "quantity": 5})
    assert _verdicts(bad)["image"]["verdict"] == "block"
    assert _verdicts({k: v for k, v in inp.items() if k != "images"})["image"]["verdict"] == "warn"


def test_new_user_exemption_probes_once_then_blocks(env):
    inp = _demo_inp()
    inp["identity"].pop("external_id")
    inp["identity"]["gtin_exemption"] = True
    assert _verdicts(inp)["gtin"]["verdict"] == "warn"                          # 没历史:放进预览试
    stores.learn_from_preview(inp, "INVALID", [{"severity": "ERROR", "code": "8560"}])
    assert (env / "cfg" / "stores_learned.json").exists()
    assert stores.capability_issues(inp)[0].startswith("gtin:需豁免/UPC")          # 学到了:下次本地就拦


def test_default_sku_rule_unchanged():
    assert sku.check("US-TBR-8P-JE7B") is None and sku.check("US-TBR-WHT-8P-JE7B-R1") is None
    assert sku.check("JP-AAAA-10ML-50P")


@pytest.mark.parametrize("rule,value,bad", [("any", "my own sku 1", False), ("any", "x" * 41, True),
                                            ({"pattern": r"ACME-\d+"}, "ACME-12", False), ({"pattern": r"ACME-\d+"}, "ACME-X", True),
                                            ({"pattern": r".+", "max_len": 5}, "123456", True)])
def test_sku_rule_configurable(rule, value, bad):
    assert bool(sku.check(value, rule)) is bad


def test_put_uses_store_sku_rule(env):
    rows = _sample_rows()[:1]
    rows[0]["sku"] = "ACME-1"
    p = _write_csv(env / "a.csv", rows)
    b = env / "b"
    assert cli.main(["upload", str(p), str(b), "--yes", "确认"]) == 1            # 默认规则:拦在建品前
    assert not _ops(env, "putListingsItem") and len(_ops(env, "putListingsItem-preview")) == 1
    _write_stores(env, sku_rule={"pattern": r"ACME-\d+"})
    assert cli.main(["put", str(b), "--yes", "确认"]) == 0
    assert _ops(env, "putListingsItem") == ["ACME-1"]


# ---------- 探测与选通道 ----------
def _zn_fake(stores_list, auths):
    def fn(args):
        if args[:2] == ["account", "stores"]:
            return stores_list
        q = json.loads(args[args.index("--query") + 1])
        return {"items": auths.get(q["account_id"], [])}
    return fn


def _auth(region="NA"):
    return {"platform_type": "amazon-sp-api", "auth_status": 1, "selling_partner_id": "ASECRETSELLER", "region": region}


def test_probe_ziniao_lists_only_authorized(monkeypatch):
    monkeypatch.setattr(detect.shutil, "which", lambda x: "/bin/ziniao-cli")
    monkeypatch.setattr(detect.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"remote_api": true}', ""))
    monkeypatch.setattr(detect, "_zn", _zn_fake([{"store_id": 1, "store_name": "甲"}, {"store_id": 2, "store_name": "乙"}], {1: [_auth("EU")]}))
    p = detect.probe_ziniao()
    assert p["available"] and p["stores"] == {"甲": "EU"} and p["unauthorized"] == 1


def test_ziniao_session_started_once_and_only_on_business_calls(monkeypatch):
    from listing.channels import ziniao
    calls = []

    def fake(cmd, **k):
        calls.append(cmd)
        out = '{"data": {"cli_session_id": "S1"}}' if cmd[1] == "session" else '{"code": 200, "error_code": 0, "data": []}'
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.delenv("ZINIAO_CLI_SESSION", raising=False)
    monkeypatch.setattr(ziniao, "_session_id", None)
    monkeypatch.setattr(ziniao.subprocess, "run", fake)
    ziniao._run(["capabilities", "--json"])
    ziniao._run(["account", "stores"])
    ziniao._run(["http", "GET", "/x"])
    assert [c[1] for c in calls] == ["capabilities", "session", "account", "http"]
    assert "--session" not in calls[0]
    assert all(c[-2:] == ["--session", "S1"] for c in calls[2:])


def test_probe_ziniao_not_installed(monkeypatch):
    monkeypatch.setattr(detect.shutil, "which", lambda x: None)
    assert detect.probe_ziniao()["available"] is False


def test_probe_ziniao_error_is_not_a_crash(monkeypatch):
    monkeypatch.setattr(detect.shutil, "which", lambda x: "/bin/x")
    monkeypatch.setattr(detect.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, '{"remote_api": true}', ""))

    def boom(args):
        raise ChannelError("紫鸟错误")
    monkeypatch.setattr(detect, "_zn", boom)
    p = detect.probe_ziniao()
    assert p["available"] is False and "探测失败" in p["note"]


def test_priority_and_detection_never_picks_fake(env, monkeypatch):
    monkeypatch.delenv("LISTING_CHANNEL")
    probes = json.loads(json.dumps(PROBE_NONE))
    probes["ziniao"].update(available=True, stores={"甲": "NA", "乙": "NA"})
    probes["spapi_direct"].update(available=True, stores={"乙": "NA", "丙": "EU"})
    monkeypatch.setattr(detect, "probe_all", lambda verify=False: probes)
    assert cli.main(["detect"]) == 0
    assert stores.view("甲")["best_channel"] == "ziniao"
    assert stores.view("乙")["channels"] == ["ziniao", "spapi_direct", "flatfile"]
    assert stores.view("丙")["best_channel"] == "spapi_direct"
    saved = (env / "cfg" / "stores_detected.json")
    assert oct(saved.stat().st_mode)[-3:] == "600" and "seller" not in saved.read_text().lower()


def test_resolve_order(env, monkeypatch):
    monkeypatch.delenv("LISTING_CHANNEL")
    monkeypatch.setattr(detect, "probe_all", lambda verify=False: PROBE_NONE)
    assert resolve_kind("无人店")[0] == "flatfile"                               # 什么都没有 → xlsx
    assert resolve_kind("x", store_cfg={"best_channel": "ziniao"})[0] == "ziniao"
    assert resolve_kind("x", store_cfg={"best_channel": "ziniao", "channel": "spapi_direct"})[0] == "spapi_direct"
    assert resolve_kind("x", store_cfg={"channel": "ziniao"}, channel="fake")[0] == "fake"


def test_no_channel_config_needed_end_to_end(env, monkeypatch):
    """没配店铺、没探测记录:用户一个字段不填,自动落到 xlsx。"""
    monkeypatch.delenv("LISTING_CHANNEL")
    monkeypatch.setattr(detect, "probe_all", lambda verify=False: PROBE_NONE)
    b = env / "b"
    assert cli.main(["upload", str(SAMPLE), str(b)]) == 2
    assert set(_states(b).values()) == {"previewed"}
    assert not list(b.glob("*.xlsx"))                                            # 没确认不导
    assert cli.main(["put", str(b), "--yes", "导出"]) == 0
    assert set(_states(b).values()) == {"exported"}
    from openpyxl import load_workbook
    ws = load_workbook(next(b.glob("flatfile-*.xlsx"))).active
    assert ws.max_row == 3 and ws.cell(2, 2).value == "US-SPR-2P-D001"
    res = {r["product_id"]: r for r in json.loads((b / "results.json").read_text())}
    assert res["DEMO-0001"]["mode"] == "flatfile" and res["DEMO-0001"]["ok"]


def test_flatfile_without_cached_schema_checks_contract_only(env):
    rows = _sample_rows()[:1]
    rows[0]["product_type"] = "ZZ_NOT_CACHED"
    b = env / "b"
    assert cli.main(["import", str(_write_csv(env / "a.csv", rows)), str(b)]) == 0
    assert cli.main(["validate", str(b), "--channel", "flatfile"]) == 0
    assert _states(b) == {"DEMO-0001": "validated"}


def test_flatfile_has_no_api():
    ch = open_channel("x", store_cfg={"channel": "flatfile"})
    with pytest.raises(ChannelError):
        ch.put_listing("S", MK, {}, confirm=True)


# ---------- 结果出口 ----------
class _Recorder:
    got = []

    def write(self, rows, dry_run=False):
        _Recorder.got = [r["pid"] for r in rows]
        return len(rows), []


def test_custom_sink(env):
    b = env / "b"
    assert cli.main(["upload", str(SAMPLE), str(b), "--yes", "确认"]) == 0
    assert cli.main(["readback", str(b), "--force-due"]) == 0
    sys.modules["_rec_sink"] = sys.modules[__name__]
    assert cli.main(["writeback", str(b), "--sink", "_rec_sink:_Recorder"]) == 0
    assert _Recorder.got == ["DEMO-0001", "DEMO-0002"]


def test_unknown_sink_refused():
    with pytest.raises(ValueError):
        output.open_sink("carrier_pigeon")


def test_store_routes_sink(env):
    assert stores.view("Demo Store").get("result_sink") is None
    _write_stores(env, result_sink="custom")
    assert stores.view("Demo Store")["result_sink"] == "custom"



def _direct(monkeypatch, http, run_dir=None):
    monkeypatch.setattr(direct.urllib.request, "urlopen", http)
    monkeypatch.setattr(direct.time, "sleep", lambda s: None)
    return direct.SpApiDirect("店", run_dir, CRED)



class _Resp:
    def __init__(self, data, status=200):
        self.data, self.status = data, status

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False



class _Http:
    """模拟 LWA + SP-API;queue 里按序给 SP-API 响应 (status, dict)。"""

    def __init__(self, queue=()):
        self.queue, self.calls, self.tokens = list(queue), [], 0

    def __call__(self, req, timeout=None):
        if "auth/o2/token" in req.full_url:
            self.tokens += 1
            return _Resp(json.dumps({"access_token": "ATOKEN", "expires_in": 3600}).encode())
        self.calls.append(req)
        status, body = self.queue.pop(0) if self.queue else (200, {"status": "ACCEPTED", "issues": []})
        data = json.dumps(body).encode()
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(data))
        return _Resp(data, status)


CRED = {"client_id": "cid", "client_secret": "csec", "refresh_token": "rtok", "seller_id": "ASECRETSELLER", "region": "eu"}



def test_direct_marked_untested():
    assert direct.SpApiDirect.tested is False and ziniao.SpApi.tested is True


def test_direct_request_shape_and_redacted_archive(monkeypatch, tmp_path):
    http = _Http()
    ch = _direct(monkeypatch, http, tmp_path)
    ch.preview_listing("SKU A", MK, {"productType": "X", "attributes": {}})
    ch.for_run_dir(tmp_path).get_listing("SKU A", MK)
    req = http.calls[0]
    assert req.get_method() == "PUT" and req.full_url.startswith("https://sellingpartnerapi-eu.amazon.com/listings/2021-08-01/items/ASECRETSELLER/SKU%20A?")
    assert "mode=VALIDATION_PREVIEW" in req.full_url and req.headers["X-amz-access-token"] == "ATOKEN"
    assert http.tokens == 1                                                       # token 复用
    arch = sorted(tmp_path.glob("*-putListingsItem-preview.json"))[0]
    assert "ASECRETSELLER" not in arch.read_text() and "ATOKEN" not in arch.read_text() and "rtok" not in arch.read_text()
    assert oct(arch.stat().st_mode)[-3:] == "600"


def test_direct_write_gate(monkeypatch):
    http = _Http()
    ch = _direct(monkeypatch, http)
    for call in (lambda: ch.put_listing("S", MK, {}), lambda: ch.delete_listing("S", MK), lambda: ch.patch_listing("S", MK, "T", [])):
        with pytest.raises(ChannelError):
            call()
    assert not http.calls


def test_direct_throttle_retries_then_ok(monkeypatch):
    http = _Http([(429, {"errors": [{"code": "QuotaExceeded"}]}), (200, {"status": "ACCEPTED", "issues": []})])
    assert _direct(monkeypatch, http).put_listing("S", MK, {}, confirm=True)["status"] == "ACCEPTED"
    assert len(http.calls) == 2


def test_direct_not_found_matches_engine_contract(monkeypatch):
    http = _Http([(404, {"errors": [{"code": "NOT_FOUND"}]})])
    with pytest.raises(ChannelError, match="NOT_FOUND"):
        _direct(monkeypatch, http).get_listing("S", MK)


def test_direct_error_raised_with_sp_api_marker(monkeypatch):
    http = _Http([(400, {"errors": [{"code": "InvalidInput"}]})])
    with pytest.raises(ChannelError, match="SP-API"):
        _direct(monkeypatch, http).get_catalog_item("B0", MK)


def test_direct_credentials_file(monkeypatch, tmp_path):
    f = tmp_path / "spapi.json"
    f.write_text(json.dumps({"client_id": "c", "client_secret": "s", "stores": {"店": {"refresh_token": "r", "seller_id": "A", "region": "na"}}}))
    monkeypatch.setenv("SPAPI_CREDENTIALS_FILE", str(f))
    assert direct.load_credentials("店")["seller_id"] == "A" and direct.load_credentials("别的店") is None
    p = detect.probe_spapi_direct()
    assert p["available"] and p["tested"] is False and p["stores"] == {"店": "NA"}
    assert open_channel("店", store_cfg={"channel": "spapi_direct"}).name == "spapi_direct"


def test_direct_env_single_store(monkeypatch, tmp_path):
    monkeypatch.setenv("SPAPI_CREDENTIALS_FILE", str(tmp_path / "nope.json"))
    for k, v in dict(SPAPI_LWA_CLIENT_ID="c", SPAPI_LWA_CLIENT_SECRET="s", SPAPI_REFRESH_TOKEN="r", SPAPI_SELLER_ID="A").items():
        monkeypatch.setenv(k, v)
    assert direct.load_credentials("任何店")["refresh_token"] == "r"
    assert detect.store_channels(dict(PROBE_NONE, spapi_direct=detect.probe_spapi_direct()), "任何店")[0] == "spapi_direct"


def test_direct_not_configured_reports_where(monkeypatch, tmp_path):
    monkeypatch.setenv("SPAPI_CREDENTIALS_FILE", str(tmp_path / "nope.json"))
    for k in ("SPAPI_LWA_CLIENT_ID", "SPAPI_LWA_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    p = detect.probe_spapi_direct()
    assert p["available"] is False and "nope.json" in p["note"]


def test_direct_free_of_ziniao_credits(env, capsys):
    b = env / "b"
    cli.main(["import", str(SAMPLE), str(b)])
    from listing.engine import batch as eng
    a = eng.parse([str(b), "--stage", "preview", "--budget", "0"])
    assert a.channel_kind is None
    a.channel_kind = "spapi_direct"
    assert eng.budget_gate(a, "preview", 100, "preview") is True
    a.channel_kind = "ziniao"
    assert eng.budget_gate(a, "preview", 100, "preview") is False


# ---------- 紫鸟通道 ----------
def _zn(monkeypatch, tmp_path):
    ch = ziniao.SpApi("店", tmp_path, _store={"store_id": 777}, _auth={"selling_partner_id": "ASECRETSELLER", "region": "NA"})
    seen = []

    def run(args, timeout=180):
        seen.append(args)
        return {"status": "VALID", "issues": []}
    monkeypatch.setattr(ziniao, "_run", run)
    return ch, seen


def test_ziniao_call_unchanged_after_refactor(monkeypatch, tmp_path):
    ch, seen = _zn(monkeypatch, tmp_path)
    ch.preview_listing("S1", MK, {"productType": "X"})
    a = seen[0]
    assert a[:3] == ["http", "PUT", "/proxy/na/listings/2021-08-01/items/ASECRETSELLER/S1"]
    assert a[a.index("--module") + 1] == "amazon-sp-api" and json.loads(a[a.index("--headers") + 1]) == {"X-Account-Id": "777"}
    assert json.loads(a[a.index("--query") + 1])["mode"] == "VALIDATION_PREVIEW"
    text = next(tmp_path.glob("01-*.json")).read_text()
    assert "ASECRETSELLER" not in text and "<sellerId>" in text


def test_ziniao_write_gate_after_refactor(monkeypatch, tmp_path):
    ch, seen = _zn(monkeypatch, tmp_path)
    with pytest.raises(ziniao.ZiniaoError):
        ch.put_listing("S1", MK, {})
    assert not seen
