# robobanker-scraper-debentures

Daily job that downloads ANBIMA's secondary-market rates for debentures
("Mercado Secundário de Debêntures - Taxas Médias") and writes them to the RoboBanker
PMS: the PU and the rates as price history, and the latest PU, yields and duration on
each debenture asset. It replaces the robobanker-jobs Node job
`node/bin/anbima/anbima_debentures.js` and reuses the assets that job created.

It is a batch command packaged as a Docker image and run by Kestra, built and shipped
like robobanker-marketdata (GitLab CI → package registry → Jenkins → Nexus → Kestra).
Python 3.11+, standard library only.

## How a run works

| Step | Source / endpoint | Requests |
|---|---|---|
| 1. Daily files for the weekdays of the last 7 days (holidays and unpublished days answer 404) | ANBIMA `merc-sec-debentures/arqs/dbYYMMDD.txt` | 6 |
| 2. ISIN, maturity, nominal value and Lei 12.431 flag of every debenture | SND (debentures.com.br) `caracteristicas_e.asp` export, tab-separated, 6 MB | 1 |
| 3. System token | PMS `POST /system/api_key/auth` or `/system/jwt/system` | 1 |
| 4. Assets by ISIN (lowercase, like the Node job) | PMS `POST /bulk/assets-external-identifiers` | 3 |
| 5. Missing assets: find by name, else create; bond; ISIN | PMS `GET /assets`, `POST /asset`, `POST /asset/<uuid>/bond`, `POST .../external-identifier` | a few on most days |
| 6. Per debenture: price history for every date in the window | PMS `POST /asset/<uuid>/price-history` (upsert) | ~1,260 |
| 7. Per debenture: newest yields, duration, PU, ISIN data | PMS `PUT /asset/<uuid>/bond`, `PUT /asset/<uuid>` | ~2,500 |

Steps 6 and 7 run on 4 parallel connections. Every write is idempotent, so the 7-day
window repeats recent days and heals a missed or failed run on its own.

### What PMS receives

Price history, per debenture and reference date (`prices` table):

| ANBIMA column | `price_type` | `is_yield` | value |
|---|---|---|---|
| PU | `lastprice` | false | BRL |
| Taxa Indicativa | `midprice` | true | rate / 100 |
| Taxa de Compra | `bidprice` | true | rate / 100 |
| Taxa de Venda | `askprice` | true | rate / 100 |
| Intervalo Indicativo Mínimo | `lowprice` | true | rate / 100 |
| Intervalo Indicativo Máximo | `highprice` | true | rate / 100 |

A rate is what ANBIMA quotes for the debenture's index (`Índice/ Correção`): the spread
over DI for `DI + x%`, the percentage of DI for `x% do DI`, the real rate for `IPCA + x%`,
the nominal rate for `PREFIXADO x%`. Missing values (`--`, `N/D`) are not sent.

From the newest date, as `tesouro_prices.js` does for government bonds:

- asset: `last_price` (PU), `last_price_date`;
- bond: `last_yield`, `bid_yield`, `ask_yield` (fractions), `duration_macaulay` (ANBIMA's
  business-day duration / 252), `unit_price` (PU), plus `cod_isin`, `maturity_date`,
  `val_nominal` and `is_incentivated` from SND.

New assets look exactly like the Node job's: `sec_type=bond`, `sub_sectype=debenture`,
name `DB | <code> | <issuer> | <dd/mm/yyyy> | <index>`, short name `DB | <code>`, issuer
by name (plus `issuer_doc_id`, the SND CNPJ when valid), BRL/BRAZIL, and a bond row whose index links point to `cash in brl`.

PMS has no slot for Desvio Padrão, % PU Par, % Reune or the NTN-B reference. They are kept,
with every other column, in the SQLite archive (`RB_DEBENTURES_ARCHIVE`, table `data`, one
row per debenture and date). ANBIMA deletes its files after three to four weeks, so this
archive is the only full history.

## Usage

```bash
pip install -e '.[dev]'
scraper-debentures                        # last 7 days -> PMS, last prices and bonds included
scraper-debentures 2026-10-08 2026-10-09  # backfill: price history only, last prices untouched
scraper-debentures --dry-run              # download and match ISINs, send nothing
scraper-debentures --no-pms --archive data.sqlite   # archive only
scraper-debentures --json-out report.json # run report (dates, counts, failures)
```

Settings are environment variables; see [.env.example](.env.example). PMS credentials are
`RB_PMS_URL` plus one of: `RB_PMS_JWT`, `RB_PMS_CLIENT_UUID` + `RB_PMS_API_KEY` (a system
API key, preferred), or `RB_PMS_SYSTEM_KEY` (what robobanker-jobs uses). The token goes in
the `Authorization` header, never in a URL, and the system key is never logged.

Exit status: 0 success; 1 when a date or a debenture failed, or no file was published in the
window (Kestra then mails the failure); 2 for bad settings.

## Deployment

- **CI** (`.gitlab-ci.yml`): lint, typecheck and tests on every branch and MR; the default
  branch publishes `<version>.dev<pipeline>` to this project's PyPI registry; a `vX.Y.Z` tag
  (must equal the `pyproject.toml` version) publishes `X.Y.Z` and triggers Jenkins.
- **Image** (`Dockerfile`, `jenkins/`): Jenkins 01 → 03 → 05 builds the image from the
  published wheel, installing offline, and pushes
  `nexus.robobanker.com.br/internal/robobanker-scraper-debentures:snapshot-vX.Y.Z`. Then 07
  (testing) and 09 (sandbox) have a Rundeck job (`upgrade-testing`, `upgrade-sandbox`) pull it
  onto the Kestra host, since Kestra cannot pull from Nexus.
  `jenkins/provision_jobs.py` creates the jobs; setup steps are in [jenkins/README.md](jenkins/README.md).
- **Schedule** (`deploy/kestra/scraper-debentures.yml`): Kestra runs the image at 08:00
  Sao Paulo time, Monday to Friday, with the archive folder mounted from
  `/opt/robobanker/scraper-debentures`. It needs the `PMS_SYSTEM_KEY` secret (or the API-key
  pair) and the `environment` env. Until the cut-over below it runs CRI/CRA only
  (`--cri-cra --no-debentures`): debentures still come from the Kestra flow `anbima_debentures`.

### Cut-over from the Node job

1. Tag `v0.1.0`, let Jenkins push the image, deploy the Kestra flow, and run it once by hand
   on sandbox. Check `report.json`: `failed` should be empty, `no_isin` a couple of codes.
2. Disable the Azkaban job `anbima_debentures` so the two jobs do not write the same assets.
3. Note on `lastprice`: the Node job stored SND's PU (`puhistorico_e.asp`, the issuer's
   curve value). This job stores ANBIMA's indicative PU, the market price, as
   `tesouro_prices.js` does for government bonds. The series changes meaning on the cut-over
   date; `% PU Par` in the archive relates the two (ANBIMA PU / curve PU).

## Development

```bash
pip install -e '.[dev]'
ruff check src tests jenkins && ruff format --check src tests jenkins && mypy src jenkins/provision_jobs.py && pytest
```

The tests use byte copies of real ANBIMA and SND files (`tests/fixtures`) and a fake PMS that
answers like the real endpoints.
