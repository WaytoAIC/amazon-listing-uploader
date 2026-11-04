"""输入契约 → putListingsItem 请求体。字段名全在 core/mapping.json,形状由 schema 推(core/schema/shape)。
raw_attributes=专家口原样覆盖;给了 schema 就剪掉不认识的属性,剪掉的写进 dropped 给人看。"""
import json
import pathlib

from listing.core.schema.shape import to_amazon

MAPPING = json.loads((pathlib.Path(__file__).resolve().parents[1] / "core" / "mapping.json").read_text())
FORMS = {m["to"]: m.get("form") for m in MAPPING["fields"]}


def _get(d, path):
    for k in path.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def flat_fields(inp):
    out = {}
    for m in MAPPING["fields"]:
        if (m.get("only_if") and not _get(inp, m["only_if"])) or (m.get("unless") and _get(inp, m["unless"])):
            continue
        v = _get(inp, m["from"])
        if v in (None, "", [], {}):
            v = _get(inp, m["default_from"]) if m.get("default_from") else m.get("default")
        if v not in (None, "", [], {}):
            out[m["to"]] = dict(m["wrap"], value=v) if m.get("wrap") else v
    return out


def derived(inp):
    offer, img, out = inp.get("offer", {}), inp.get("images", {}), {}
    if offer.get("skip_offer"):
        out["skip_offer"] = True
    else:
        if "price" not in offer: raise ValueError("offer.skip_offer=false 时必须给 offer.price")  # noqa: E701
        cur, fc = offer.get("currency", "USD"), offer.get("fulfillment_channel_code", "DEFAULT")
        out["purchasable_offer"] = {"currency": cur, "our_price": [{"schedule": [{"value_with_tax": offer["price"]}]}]}
        out["fulfillment_availability"] = {"fulfillment_channel_code": fc,
                                           **({"quantity": int(offer.get("quantity", 0))} if fc == "DEFAULT" else {})}
        out["list_price"] = {"currency": cur, "value": offer.get("list_price", offer["price"])}
        out.update({"merchant_shipping_group": offer["merchant_shipping_group"]} if offer.get("merchant_shipping_group") else {})
    if img.get("main"):
        out["main_product_image_locator"] = {"media_location": img["main"]}
    for i, u in enumerate(img.get("others", [])[:8], 1):
        out[f"other_product_image_locator_{i}"] = {"media_location": u}
    return out


def build(inp, schema=None, dropped=None):
    mk = inp["store"]["marketplace_id"]
    flat = {**flat_fields(inp), **derived(inp)}
    A = {k: to_amazon(k, v, schema, mk, FORMS.get(k, "object" if isinstance(v, dict) else "value")) for k, v in flat.items()}
    A.update(inp.get("raw_attributes", {}))
    if schema:
        known = schema.get("properties", {})
        dropped is not None and dropped.extend(k for k in A if k not in known)
        A = {k: v for k, v in A.items() if k in known}
    return {"productType": inp["product_type"], "requirements": inp.get("requirements", "LISTING"), "attributes": A}
