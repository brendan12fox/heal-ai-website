# © 2025 HEAL-AI. All Rights Reserved.
"""Learned site/unit labels for Care Team workspace tagging.

Free-text entry; values accumulate for autocomplete. No user accounts.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_PATH = ROOT / "data" / "workspace_vocab.json"

SITES_UNITS_HEADERS = ["site", "unit", "updated"]


def normalize_label(value: str) -> str:
    return " ".join((value or "").strip().split())[:80]


def _empty_vocab() -> dict:
    return {"sites": [], "units": [], "pairs": []}


def _load_local() -> dict:
    if not LOCAL_PATH.exists():
        return _empty_vocab()
    try:
        data = json.loads(LOCAL_PATH.read_text())
        for key in ("sites", "units", "pairs"):
            data.setdefault(key, [])
        return data
    except Exception:
        return _empty_vocab()


def _save_local(data: dict) -> None:
    LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_PATH.write_text(json.dumps(data, indent=2))


def _dedupe_sorted(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        label = normalize_label(raw)
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(label)
    return sorted(out, key=str.casefold)


def list_sites() -> list[str]:
    local = _load_local()
    sheet_sites = _sheet_values("site")
    return _dedupe_sorted(local.get("sites", []) + sheet_sites)


def list_units(site: str = "") -> list[str]:
    local = _load_local()
    sheet_units = _sheet_values("unit", site=site)
    return _dedupe_sorted(local.get("units", []) + sheet_units)


def remember_workspace(site: str, unit: str) -> tuple[str, str]:
    site = normalize_label(site)
    unit = normalize_label(unit)
    if not site and not unit:
        return site, unit

    data = _load_local()
    if site and site not in data["sites"]:
        data["sites"].append(site)
    if unit and unit not in data["units"]:
        data["units"].append(unit)
    pair = {"site": site, "unit": unit}
    if site or unit:
        known = {(p.get("site", ""), p.get("unit", "")) for p in data.get("pairs", [])}
        if (site, unit) not in known:
            data.setdefault("pairs", []).append(pair)
    data["sites"] = _dedupe_sorted(data["sites"])
    data["units"] = _dedupe_sorted(data["units"])
    _save_local(data)
    _try_append_sheet_pair(site, unit)
    return site, unit


def _sheet_client():
    try:
        import os
        import json as json_mod
        import gspread
        from oauth2client.service_account import ServiceAccountCredentials

        scope = [
            "https://spreadsheets.google.com/feeds",
            "https://www.googleapis.com/auth/drive",
        ]
        creds_dict = None
        try:
            import streamlit as st

            creds_dict = st.secrets.get("google_service_account")
        except Exception:
            creds_dict = None
        if not creds_dict:
            raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
            if raw:
                creds_dict = json_mod.loads(raw)
        if not creds_dict or creds_dict.get("project_id") == "your-project-id":
            return None
        creds = ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, scope)
        client = gspread.authorize(creds)
        sheet_id = os.getenv("GOOGLE_SHEET_ID")
        if sheet_id:
            return client.open_by_key(sheet_id)
        return client.open("Search_Log")
    except Exception:
        return None


def _sites_units_worksheet():
    spreadsheet = _sheet_client()
    if not spreadsheet:
        return None
    try:
        import gspread

        try:
            return spreadsheet.worksheet("Sites_Units")
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(
                title="Sites_Units", rows=1000, cols=len(SITES_UNITS_HEADERS)
            )
            ws.append_row(SITES_UNITS_HEADERS)
            return ws
    except Exception:
        return None


def _sheet_values(kind: str, site: str = "") -> list[str]:
    ws = _sites_units_worksheet()
    if not ws:
        return []
    try:
        rows = ws.get_all_records()
        values: list[str] = []
        site_norm = normalize_label(site).casefold()
        for row in rows:
            if kind == "site":
                values.append(str(row.get("site", "")))
            elif kind == "unit":
                row_site = normalize_label(str(row.get("site", ""))).casefold()
                if site_norm and row_site and row_site != site_norm:
                    continue
                values.append(str(row.get("unit", "")))
        return values
    except Exception:
        return []


def _try_append_sheet_pair(site: str, unit: str) -> None:
    ws = _sites_units_worksheet()
    if not ws or (not site and not unit):
        return
    try:
        existing = ws.get_all_records()
        for row in existing:
            if (
                normalize_label(str(row.get("site", ""))).casefold() == site.casefold()
                and normalize_label(str(row.get("unit", ""))).casefold() == unit.casefold()
            ):
                return
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws.append_row([site, unit, now])
    except Exception:
        return
