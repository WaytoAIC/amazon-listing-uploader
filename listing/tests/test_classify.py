# -*- coding: utf-8 -*-
"""产品类型判定与规则库(零积分,假信号/假通道)。"""
import csv
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from listing import cli  # noqa: E402
from listing.core import classify as C, contract, fill, sku  # noqa: E402

SAMPLE = ROOT / "listing/fixtures/sample_upload.csv"
MK = "ATVPDKIKX0DER"


def items(**counts):
    return [{"asin": f"{k}{i}", "title": "t", "product_type": k, "best_rank": 1, "nodes": ["N"], "item_type_keyword": "kw", "attrs": ["color", "item_name"]}
            for k, n in counts.items() for i in range(n)]


class Api:
    def __init__(self, rec=("A",), its=None, fail=None):
        self.rec, self.its, self.fail, self.calls = rec, its or [], fail, []

    def search_product_types(self, mk, item_name=None, keywords=None):
        self.calls.append("rec")
        if self.fail == "rec":
            raise RuntimeError("boom")
        return {"productTypes": [{"name": n} for n in self.rec]}

    def search_catalog_items(self, mk, keywords, included_data=None, page_size=20):
        self.calls.append(("cat", keywords))
        if self.fail == "cat":
            raise RuntimeError("boom")
        return {"items": [{"asin": i["asin"], "productTypes": [{"productType": i["product_type"]}],
                           "attributes": {"item_type_keyword": [{"value": "kw"}], "color": [{}], "item_name": [{}]}} for i in self.its]}


@pytest.fixture
def rules(monkeypatch, tmp_path):
    p = tmp_path / "rules.json"
    d = C.load_rules()
    d["mappings"] = []
    p.write_text(json.dumps(d))
    monkeypatch.setattr(C, "RULES", p)
    return d


def test_both_signals_agree_passes_high(rules):
    d = C.decide(["A"], items(A=11, B=9), rules)
    assert (d["status"], d["product_type"], d["confidence"]) == ("auto", "A", "高")


def test_competitors_near_unanimous_beat_recommendation(rules):
    d = C.decide(["WILDLIFE_FEEDER"], items(STORAGE_HOOK=20), rules)
    assert (d["status"], d["product_type"], d["confidence"]) == ("auto", "STORAGE_HOOK", "中")


def test_conflict_stops_for_a_person_with_both_candidates(rules):
    d = C.decide(["SKIN_TREATMENT_MASK"], items(SLEEP_MASK=11, THERMAL=7), rules)
    assert d["status"] == "review" and d["product_type"] is None
    assert d["candidates"][:2] == ["SKIN_TREATMENT_MASK", "SLEEP_MASK"]


def test_generic_type_needs_both_signals_and_strong_vote(rules):
    d = C.decide(["TOYS_AND_GAMES"], items(TOYS_AND_GAMES=16, PARTY_FAVOR=4), rules)
    assert (d["status"], d["confidence"]) == ("auto", "中")
    assert C.decide(["TOYS_AND_GAMES"], items(TOYS_AND_GAMES=11, PARTY_FAVOR=9), rules)["status"] == "review"
    assert C.decide(["WATER_FLOAT"], items(TOYS_AND_GAMES=20), rules)["status"] == "review"
    assert "宽泛" in C.decide(["FOOD_BLENDER"], items(KITCHEN=11, PITCHER=7), rules)["reason"]


def test_too_few_competitors_stops(rules):
    d = C.decide(["A"], items(A=3), rules)
    assert d["status"] == "review" and "太少" in d["reason"]


def test_mapping_hit_is_exact_and_costs_nothing(rules):
    C.add_mapping(rules, "picture frames", "PICTURE_FRAME", "人定:负责人", item_type_keyword="magnetic-frames")
    api = Api()
    r = C.classify(api, MK, {"keyword": "Picture Frame"}, rules)
    assert r["product_type"] == "PICTURE_FRAME" and r["credits"] == 0 and r["item_type_keyword"] == "magnetic-frames" and not api.calls
    C.classify(api, MK, {"keyword": "picture frame hanging kit"}, rules)   # 子串不算命中
    assert api.calls


def test_add_mapping_replaces_same_term(rules):
    C.add_mapping(rules, "x y", "A", "人定:负责人")
    C.add_mapping(rules, "y x", "B", "人定:负责人")
    assert [m["product_type"] for m in rules["mappings"]] == ["B"]


def test_classify_returns_evidence_and_excludes_own_asin(rules):
    its = items(A=20)
    r = C.classify(Api(its=its), MK, {"title": "A long, title here", "keyword": "kw"}, rules, exclude=["A0"],
                   schema_of=lambda pt: {"properties": {"item_type_keyword": {"items": {"properties": {"value": {"anyOf": [{"enum": ["kw"]}]}}}}}})
    assert r["status"] == "auto" and r["credits"] == 2 and r["item_type_keyword"] == "kw"
    assert r["votes"][0]["votes"] == 19 and "A0" not in [c["asin"] for c in r["competitors"]]
    assert r["structure"]["filled_by_most"] == ["color"]     # 文案属性不进结构


@pytest.mark.parametrize("fail", ["rec", "cat"])
def test_api_failure_stops_never_guesses(rules, fail):
    r = C.classify(Api(its=items(A=20), fail=fail), MK, {"keyword": "kw"}, rules)
    assert r["status"] == "review" and "失败" in r["reason"]


def test_no_channel_and_no_mapping_says_what_to_do(rules):
    r = C.classify(None, MK, {"keyword": "kw"}, rules)
    assert r["status"] == "review" and "detect" in r["reason"]


def test_classify_marks_keyword_outside_enum(rules):
    enum = {"properties": {"item_type_keyword": {"items": {"properties": {"value": {"anyOf": [{"enum": ["other"]}]}}}}}}
    r = C.classify(Api(its=items(A=20)), MK, {"keyword": "x"}, rules, schema_of=lambda pt: enum)
    assert r["item_type_keyword"] == "kw" and r["item_type_keyword_in_enum"] is False


def test_item_type_keyword_only_from_enum():
    its = [dict(i, item_type_keyword="free text") for i in items(A=3)] + items(A=1)
    assert C.pick_item_type_keyword(its, "A", ["kw"]) == "kw"
    assert C.pick_item_type_keyword(its, "A", ["other"]) is None


def test_itk_note_flags_value_outside_enum():
    inp = {"product_type": "TABLECLOTH", "store": {"marketplace_id": MK}, "identity": {"item_type_keyword": "white lace"}}
    assert "枚举" in C.itk_note(inp)
    assert C.itk_note(dict(inp, identity={"item_type_keyword": "tablecloths"})) is None


def _no_type_csv(path):
    rows = list(csv.DictReader(SAMPLE.open(encoding="utf-8")))[:1]
    rows[0]["product_type"] = ""
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path, rows[0]["item_type_keyword"]


from listing.tests.conftest import schema  # noqa: E402

SCHEMA = schema()
SCHEMA = dict(SCHEMA, required=SCHEMA["required"] + ["color", "regulatory_compliance_certification", "warranty_description"],
              properties=dict(SCHEMA["properties"], warranty_description={"type": "array", "items": {"type": "object", "properties": {"value": {"type": "string"}}}}))


def _stub(result, schema=None):
    fn = lambda inp, facts: dict(result)  # noqa: E731
    fn.budget = lambda n: True
    fn.schema = lambda inp, pt: schema
    return fn


def _filler(result, schema=None, store=None):
    f = fill.Filler(_stub(result, schema), lambda name: store or {})
    f.markets = contract.MARKETPLACES
    return f


AUTO = {"status": "auto", "product_type": "SPRAY_BOTTLE", "confidence": "高", "reason": "两路一致", "item_type_keyword": "spray-bottles", "query": "q",
        "_attr_values": {"SPRAY_BOTTLE": {"color": [{"value": "Clear"}], "regulatory_compliance_certification": [{"value": "x"}],
                                          "warranty_description": [{"value": "Lifetime warranty"}]}}}


def _bare(**kw):
    return {"store": {"name": "S", "marketplace_id": MK}, "offer": {"skip_offer": True},
            "content": {"title": "Glass Spray Bottle, 4 Pack", "bullets": ["x"], "description": "d"}, **kw}


def test_given_values_are_kept_and_not_listed():
    inp = _bare(sku="MY-SKU", product_type="SPRAY_BOTTLE", identity={"brand": "B", "item_type_keyword": "k", "model_number": "M"})
    done, errs = _filler(AUTO).fill(inp)
    assert inp["sku"] == "MY-SKU" and inp["identity"]["brand"] == "B" and not done and not errs


def test_missing_fields_generated_and_listed_for_review():
    inp = _bare()
    done, errs = _filler(AUTO, store={"brand": "B", "site": "US"}).fill(inp)
    got = {d["字段"]: d for d in done}
    assert not errs and inp["sku"].startswith("US-SPR-4P-") and inp["product_id"] == inp["sku"]
    assert inp["identity"]["brand"] == "B" and inp["identity"]["item_type_keyword"] == "spray-bottles"
    assert inp["attributes"]["number_of_items"] == 4
    assert {"product_type", "brand", "item_type_keyword", "sku", "number_of_items"} <= set(got)
    assert "待用户校验" in inp["provenance"]["sku"]["note"]


def test_sku_is_stable_and_works_for_new_type():
    a, new = sku.generate("US", "ZZ_NEW_TYPE", 2, None, "seed")
    assert new and a == sku.generate("US", "ZZ_NEW_TYPE", 2, None, "seed")[0] and sku.check(a) is None
    assert sku.suggest_code("SPRAY_BOTTLE") not in sku.codes().values()


@pytest.mark.parametrize("title,n", [("x 2 Pack", 2), ("36 Pcs bags", 36), ("Set of 8 Runners", 8), ("Pack of 4", 4), ("16oz cup", None), ("24-Count", 24)])
def test_pack_from_title(title, n):
    assert sku.pack_from_title(title) == n


def test_title_without_pack_defaults_to_one_low_confidence():
    inp = _bare()
    inp["content"]["title"] = "Glass Spray Bottle"
    done, _ = _filler(AUTO, store={"brand": "B"}).fill(inp)
    row = next(d for d in done if d["字段"] == "sku")
    assert "-1P-" in inp["sku"] and row["置信"] == "低" and "按 1 件" in row["说明"]


def test_brand_never_guessed():
    _, errs = _filler(AUTO, store={}).fill(_bare())
    assert any(e.startswith("brand:") for e in errs)
    _, errs = _filler(AUTO, store={"brands": ["A", "B"]}).fill(_bare())
    assert any(e.startswith("brand:") for e in errs)


def test_store_sku_rule_that_cannot_be_met_reports():
    _, errs = _filler(AUTO, store={"brand": "B", "sku_rule": {"pattern": "^ACME-.*$"}}).fill(_bare())
    assert any(e.startswith("sku:") for e in errs)


def test_required_attrs_copied_from_competitors_but_compliance_never():
    inp = _bare()
    done, errs = _filler(AUTO, SCHEMA, {"brand": "B"}).fill(inp)
    assert inp["raw_attributes"]["color"][0]["value"] == "Clear"
    assert next(d for d in done if d["字段"] == "color")["置信"] == "低"
    assert "regulatory_compliance_certification" not in inp["raw_attributes"] and any("合规硬项" in e for e in errs)
    assert "warranty_description" not in inp["raw_attributes"] and any(e.startswith("warranty_description") for e in errs)


def test_user_filled_attribute_is_shaped_and_kept():
    inp = _bare(raw_attributes={"warranty_description": "1 year"})
    _, errs = _filler(AUTO, SCHEMA, {"brand": "B"}).fill(inp)
    assert not any(e.startswith("warranty_description") for e in errs)
    assert inp["raw_attributes"]["warranty_description"][0]["value"] == "1 year"


def test_given_type_with_gaps_checks_type_and_flags_conflict():
    inp = _bare(product_type="KITCHEN")
    done, _ = _filler(dict(AUTO, _attr_values={"KITCHEN": {"color": [{"value": "Red"}]}}), SCHEMA, {"brand": "B"}).fill(inp)
    assert inp["product_type"] == "KITCHEN"
    assert "SPRAY_BOTTLE" in next(d for d in done if d["字段"] == "product_type")["说明"]


def test_import_generates_and_writes_review_file(tmp_path, capsys):
    p, _ = _no_type_csv(tmp_path / "a.csv")
    b = tmp_path / "b"
    ok, bad, fresh = contract.import_batch(p, b, filler=_filler(AUTO))
    assert (ok, bad) == (1, 0) and fresh
    inp = json.loads(next(b.glob("DEMO-*.json")).read_text())
    assert inp["product_type"] == "SPRAY_BOTTLE"
    assert "product_type" in (b / "待校验.csv").read_text(encoding="utf-8-sig")


def test_reimport_same_file_costs_nothing_and_is_not_fresh(tmp_path):
    p, _ = _no_type_csv(tmp_path / "a.csv")
    b = tmp_path / "b"
    contract.import_batch(p, b, filler=_filler(AUTO))
    f = _filler({"status": "review"})    # 再判就会失败
    assert contract.import_batch(p, b, filler=f)[2] == 0


def test_import_review_fails_that_row_with_candidates(tmp_path, capsys):
    p, _ = _no_type_csv(tmp_path / "a.csv")
    res = contract.import_batch(p, tmp_path / "b", filler=_filler(
        {"status": "review", "product_type": None, "reason": "两路不一致", "candidates": ["A", "B"], "query": "kw"}))
    assert res[:2] == (0, 1)
    out = capsys.readouterr().out
    assert "['A', 'B']" in out and "rules add" in out


def test_import_budget_refuses_before_spending(tmp_path):
    p, _ = _no_type_csv(tmp_path / "a.csv")
    f = _filler(AUTO)
    f.classifier.budget = lambda n: False
    with pytest.raises(ValueError, match="超预算"):
        contract.import_batch(p, tmp_path / "b", filler=f)


def test_upload_with_yes_stops_when_new_fields_were_generated(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("LISTING_CONFIG", str(tmp_path / "cfg"))
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    monkeypatch.setenv("LISTING_FAKE_STATE", str(tmp_path / "fake.json"))
    monkeypatch.setattr(cli, "filling", lambda c: _filler(AUTO))
    p, _ = _no_type_csv(tmp_path / "a.csv")
    b = tmp_path / "b"
    cli.main(["upload", str(p), str(b), "--yes", "确认"])
    assert "先校验" in capsys.readouterr().out
    assert not (b / "confirm-put.txt").exists()
    cli.main(["upload", str(p), str(b), "--yes", "确认"])       # 校验后同命令再跑才算确认
    assert "确认语: 确认" in (b / "confirm-put.txt").read_text()


def test_upload_review_then_rules_add_closes_the_loop(rules, monkeypatch, tmp_path):
    """假通道无竞品 → 停下给人选;人 rules add 后同一文件重导 0 积分通过。"""
    monkeypatch.setenv("LISTING_CONFIG", str(tmp_path / "cfg"))
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    monkeypatch.setenv("LISTING_FAKE_STATE", str(tmp_path / "fake.json"))
    p, kw = _no_type_csv(tmp_path / "a.csv")
    b = tmp_path / "batch"
    assert cli.main(["import", str(p), str(b)]) == 1
    assert cli.main(["rules", "add", kw, "SPRAY_BOTTLE", "--by", "测试"]) == 0
    assert cli.main(["import", str(p), str(b)]) == 0
    assert json.loads(next(b.glob("DEMO-*.json")).read_text())["product_type"] == "SPRAY_BOTTLE"


def test_classify_cli_exit_code_and_evidence_file(rules, monkeypatch, tmp_path):
    monkeypatch.setenv("LISTING_CONFIG", str(tmp_path / "cfg"))
    monkeypatch.setenv("LISTING_CHANNEL", "fake")
    monkeypatch.setenv("LISTING_FAKE_STATE", str(tmp_path / "fake.json"))
    d = tmp_path / "ev"
    assert cli.main(["classify", "--keyword", "spray bottle", "--store", "S", "--run-dir", str(d)]) == 3
    assert list(d.glob("classify-*.json"))


def test_catalog_search_escapes_commas():
    from listing.channels.spapi_common import SpApiBase
    seen = {}

    class S(SpApiBase):
        def __init__(self):
            pass

        def _call(self, method, path, query=None, **kw):
            seen.update(query)
            return {}

    for m in S.__abstractmethods__:
        setattr(S, m, lambda *a, **k: None)
    S.__abstractmethods__ = frozenset()
    S().search_catalog_items(MK, "a, b")
    assert seen["keywords"] == "a  b"      # 逗号在接口里是"多个词"的分隔符
