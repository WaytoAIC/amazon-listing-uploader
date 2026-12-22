# Agent guide

Upload finished Amazon listings. Generated values are drafts: a human checks them before anything is written to a store.

## Flow

1. `python3 -m listing.cli detect` to see available channels. It only uses free interfaces.
2. `python3 -m listing.cli upload <file> <batch> --store <store> --marketplace US --budget <credits>`. It stops before writing.
3. Show the user `<batch>/待校验.csv` and the preview result.
4. After the user confirms, run `python3 -m listing.cli put <batch> --yes "<the user's exact words>"`.
5. `readback`, then `writeback`. Results are in `<batch>/results.json` and `results.csv`.

Never invent the `--yes` text. Never write to a store without the user's confirmation.

## When a row fails

| Message starts with | Means | What to do |
|---|---|---|
| `product_type:` | The two signals disagree, or competitors are too few or too broad | Show the candidates, then `listing.cli rules add "<term>" <TYPE> --by <who>` and import again |
| `brand:` | No single brand is configured | Ask the user. Never guess a brand |
| `external_id:` | No UPC/EAN and no GTIN exemption | Ask for an identifier, or set `gtin_exemption` in `stores.json` if the store has one |
| `sku:` | The store's custom SKU rule cannot be met | Ask the user for a SKU |
| A compliance attribute, or a seller declaration such as warranty | Must come from the seller | Ask the user, then add a `raw_attributes.<attribute>` column |
| `content.` | Title, bullets or description missing | This tool does not write copy. Ask the user or use another generator |

## Adding a channel

| Channel | Needs | Check |
|---|---|---|
| Ziniao proxy | `ziniao-cli` 1.3 or later installed and logged in (`npm install -g @ziniao-open/cli`), store authorised for `amazon-sp-api` | `listing.cli detect` |
| Direct SP-API | `~/.config/listing/spapi.json` or `SPAPI_*` env vars with LWA credentials, refresh token and seller id | `listing.cli detect --verify` |
| xlsx | `openpyxl` | Align columns with the current category template before uploading |

Direct SP-API has only been tested with mocked HTTP. Try one reversible test item first.

## Hard rules

- Copy only product type, category and attribute structure from competitors. Never copy their text or images.
- Do not guess brands, identifiers, compliance attributes or seller declarations.
- Keep credentials out of the repository and out of chat.
