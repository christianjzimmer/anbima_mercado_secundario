"""Command line: scrape ANBIMA debenture rates and push them to the PMS.

    scraper-debentures                      # weekdays of the last 7 days -> PMS (+ archive)
    scraper-debentures 2026-10-08           # (re)send specific dates: price history only
    scraper-debentures --dry-run            # download and match, send nothing
    scraper-debentures --cri-cra            # also send the ANBIMA CRI/CRA rates (opt-in, never on by default)
    scraper-debentures --cri-cra --no-debentures   # CRI/CRA only: the debenture file is not touched
    scraper-debentures --no-pms --archive data.sqlite   # archive only, no PMS

Settings come from the environment (Kestra sets them), see .env.example.
Exit status: 0 success, 1 any date, debenture or (with --cri-cra) CRI/CRA title failed or nothing was published
(an empty CRI/CRA export counts), 2 bad usage.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from typing import Any

from . import __version__, anbima, cri_cra, snd
from .anbima import Row
from .archive import Archive
from .cri_cra_sync import CriCraSync
from .pms import PmsClient, PmsError
from .sync import Sync

log = logging.getLogger("robobanker_scraper_debentures")


def candidate_dates(days: int, today: datetime.date | None = None) -> list[datetime.date]:
    """Weekdays from ``days`` calendar days ago up to today, oldest first."""
    today = today or datetime.date.today()
    dates = (today - datetime.timedelta(days=offset) for offset in range(days, -1, -1))
    return [date for date in dates if date.weekday() < 5]


def iso_date(value: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}") from None


def parser() -> argparse.ArgumentParser:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="scraper-debentures", description=__doc__.split("\n\n")[0])
    p.add_argument(
        "dates",
        nargs="*",
        type=iso_date,
        metavar="YYYY-MM-DD",
        help="reference dates to (re)send; they update price history only, not last prices",
    )
    p.add_argument(
        "--days",
        type=int,
        default=int(env("RB_LOOKBACK_DAYS", "7")),
        help="without dates: calendar days to look back (default %(default)s, env RB_LOOKBACK_DAYS)",
    )
    p.add_argument(
        "--archive",
        default=env("RB_DEBENTURES_ARCHIVE") or None,
        help="SQLite file keeping every column (env RB_DEBENTURES_ARCHIVE)",
    )
    p.add_argument("--no-pms", action="store_true", help="do not talk to the PMS (archive only)")
    p.add_argument(
        "--cri-cra",
        action="store_true",
        help="also download the ANBIMA CRI/CRA file and send it (off by default: it writes to the shared price store)",
    )
    p.add_argument(
        "--no-debentures",
        action="store_true",
        help="skip the debenture file (no download, archive or PMS write); needs --cri-cra",
    )
    p.add_argument("--dry-run", action="store_true", help="download, parse and match ISINs; send nothing")
    p.add_argument(
        "--workers",
        type=int,
        default=int(env("RB_PMS_WORKERS", "4")),
        help="parallel PMS requests (default %(default)s, env RB_PMS_WORKERS)",
    )
    p.add_argument("--json-out", help="write the run report as JSON to this file")
    p.add_argument("--log-level", default=env("RB_LOG_LEVEL", "INFO"))
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def pms_client() -> PmsClient:
    env = os.environ.get
    url = env("RB_PMS_URL")
    if not url:
        raise ValueError("RB_PMS_URL is not set")
    return PmsClient(
        url,
        jwt=env("RB_PMS_JWT") or None,
        client_uuid=env("RB_PMS_CLIENT_UUID") or None,
        api_key=env("RB_PMS_API_KEY") or None,
        system_key=env("RB_PMS_SYSTEM_KEY") or None,
        timeout=float(env("RB_HTTP_TIMEOUT", "120")),
    )


def fetch(dates: list[datetime.date], archive: Archive | None, report: dict[str, Any]) -> list[Row]:
    rows: list[Row] = []
    for date in dates:
        try:
            text = anbima.download(date)
            if text is None:
                log.info("%s: not published", date)
                report["not_published"].append(date.isoformat())
                continue
            parsed = anbima.parse(text, date)
        except Exception as exc:  # one bad day must not stop the others
            log.error("%s: FAILED: %s", date, exc)
            report["errors"][date.isoformat()] = str(exc)
            continue
        if archive:
            archive.save(parsed)
        log.info("%s: %d debentures", date, len(parsed))
        report["published"].append(date.isoformat())
        rows += parsed
    return rows


def push(rows: list[Row], client: PmsClient | None, args: argparse.Namespace, report: dict[str, Any]) -> None:
    """Match ISINs in SND, then send to the PMS (``client`` is None on a dry run)."""
    try:
        characteristics = snd.parse(snd.download())
    except Exception as exc:
        report["errors"]["snd"] = str(exc)
        log.error("SND: %s", exc)
        return
    if client is None:
        codes = {row["codigo"] for row in rows}
        report["pms"] = {"debentures": len(codes), "no_isin": sorted(codes - set(characteristics))}
        log.info("dry run: %d debentures, %d without ISIN", len(codes), len(report["pms"]["no_isin"]))
        return
    try:
        result = Sync(client, workers=args.workers, snapshot=not args.dates).run(rows, characteristics)
    except PmsError as exc:  # token, ISIN identifier or lookup: nothing could be sent
        report["errors"]["pms"] = str(exc)
        log.error("%s", exc)
        return
    report["pms"] = result.as_dict()
    report["pms_requests"] = client.requests
    log.info(
        "PMS: %d debentures, %d found, %d created, %d updated, %d prices, %d without ISIN, %d failed",
        result.debentures,
        result.found,
        len(result.created),
        result.updated,
        result.prices,
        len(result.no_isin),
        len(result.failed),
    )


def push_cri_cra(client: PmsClient | None, args: argparse.Namespace, report: dict[str, Any]) -> None:
    """Download the ANBIMA CRI/CRA file once and send it (``client`` is None on a dry run)."""
    try:
        data = cri_cra.download()
        if data is None:
            log.error("CRI/CRA: not published (the export always carries the last 5 business days)")
            report["errors"]["cri_cra"] = "not published"
            return
        rows = cri_cra.parse(data)
        if args.dates:
            wanted = {date.isoformat() for date in args.dates}
            rows = [row for row in rows if row["data_referencia"] in wanted]
        if client is None:
            titles = {row["codigo"]: row["tipo"] for row in rows}
            tipos = {tipo: list(titles.values()).count(tipo) for tipo in ("cri", "cra")}
            report["cri_cra"] = {"rows": len(rows), "titles": len(titles), "tipos": tipos}
            log.info("dry run: %d CRI/CRA rows, %d titles", len(rows), len(titles))
            return
        if not rows:
            return
        result = CriCraSync(client, workers=args.workers, snapshot=not args.dates).run(rows)
    except Exception as exc:  # the debenture part is already done: report, do not crash
        report["errors"]["cri_cra"] = str(exc)
        log.error("CRI/CRA: %s", exc)
        return
    report["cri_cra"] = result.as_dict()
    log.info(
        "CRI/CRA: %d titles, %d found, %d created, %d updated, %d prices, %d skipped, %d failed; "
        "debtors: %d matched, %d missed, results %s",
        result.titles,
        result.found,
        len(result.created),
        result.updated,
        result.prices,
        result.skipped,
        len(result.failed),
        result.debtors_matched,
        len(result.debtors_missed),
        result.debtor_results,
    )


def run(args: argparse.Namespace) -> int:
    dates = sorted(set(args.dates)) or candidate_dates(args.days)
    report: dict[str, Any] = {
        "version": __version__,
        "published": [],
        "not_published": [],
        "errors": {},
        "pms": None,
        "cri_cra": None,
    }
    if args.no_debentures and not args.cri_cra:
        raise ValueError("--no-debentures needs --cri-cra")
    client = None if args.no_pms or args.dry_run else pms_client()  # fail on settings before downloading

    rows: list[Row] = []
    if not args.no_debentures:
        archive = Archive(args.archive) if args.archive else None
        try:
            rows = fetch(dates, archive, report)
        finally:
            if archive:
                archive.close()
        if not report["published"]:
            report["errors"]["anbima"] = f"no file published for {dates[0]}..{dates[-1]}"
            log.error(report["errors"]["anbima"])
    report["rows"] = len(rows)

    if rows and not args.no_pms:
        push(rows, client, args, report)
    if args.cri_cra and not args.no_pms:
        push_cri_cra(client, args, report)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as out:
            json.dump(report, out, indent=2, ensure_ascii=False)
    failed = report["errors"] or (report["pms"] or {}).get("failed") or (report["cri_cra"] or {}).get("failed")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    try:
        return run(args)
    except ValueError as exc:  # settings
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
