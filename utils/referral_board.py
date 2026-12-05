# © 2025 HEAL-AI. All Rights Reserved.
"""Originator-owned referral board. Local JSON for demo; Google Sheet when configured.

Stores no name, MRN, or DOB — only ZIP, need, resource, status, optional note.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

STATUSES = [
    "List given",
    "Reached org",
    "Patient connected",
    "Not connected",
    "Unknown",
]

BOARD_HEADERS = [
    "id",
    "created",
    "updated",
    "site",
    "unit",
    "zip",
    "category",
    "resource_name",
    "status",
    "note",
    "criteria",
    "search_group",
]

ROOT = Path(__file__).resolve().parent.parent
LOCAL_PATH = ROOT / "data" / "referral_board.json"


def _empty_board() -> dict:
    return {"referrals": []}


def _load_local() -> dict:
    if not LOCAL_PATH.exists():
        return _empty_board()
    try:
        return json.loads(LOCAL_PATH.read_text())
    except Exception:
        return _empty_board()


def _save_local(board: dict) -> None:
    LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_PATH.write_text(json.dumps(board, indent=2))


def list_referrals(site: str = "", unit: str = "", scope: str = "all") -> list[dict]:
    rows = _load_local().get("referrals", [])
    rows = sorted(rows, key=lambda r: r.get("updated") or r.get("created") or "", reverse=True)
    if scope == "mine" and (site or unit):
        site_key = (site or "").casefold()
        unit_key = (unit or "").casefold()

        def _match(row: dict) -> bool:
            row_site = (row.get("site") or "").casefold()
            row_unit = (row.get("unit") or "").casefold()
            if site_key and row_site != site_key:
                return False
            if unit_key and row_unit != unit_key:
                return False
            return True

        rows = [r for r in rows if _match(r)]
    return rows


def save_referral(
    zip_code: str,
    category: str,
    resource_name: str,
    note: str = "",
    criteria: str = "",
    status: str = "List given",
    site: str = "",
    unit: str = "",
    search_group: str = "",
    remember_site: bool = True,
) -> dict:
    if remember_site:
        from utils.workspace_vocab import remember_workspace

        site, unit = remember_workspace(site, unit)
    board = _load_local()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = {
        "id": f"R-{uuid.uuid4().hex[:8]}",
        "created": now,
        "updated": now,
        "site": site,
        "unit": unit,
        "zip": zip_code.strip(),
        "category": category,
        "resource_name": resource_name.strip(),
        "status": status if status in STATUSES else "List given",
        "note": (note or "").strip()[:240],
        "criteria": (criteria or "").strip()[:240],
        "search_group": (search_group or "").strip()[:32],
    }
    board["referrals"].append(row)
    _save_local(board)
    _try_append_sheet(row)
    return row


def save_referrals_batch(
    zip_code: str,
    category: str,
    resource_names: list[str],
    note: str = "",
    criteria: str = "",
    site: str = "",
    unit: str = "",
    search_group: str = "",
) -> list[dict]:
    from utils.workspace_vocab import remember_workspace

    site, unit = remember_workspace(site, unit)
    if not search_group:
        search_group = f"S-{uuid.uuid4().hex[:8]}"
    saved: list[dict] = []
    for name in resource_names:
        cleaned = (name or "").strip()
        if not cleaned:
            continue
        saved.append(
            save_referral(
                zip_code=zip_code,
                category=category,
                resource_name=cleaned,
                note=note,
                criteria=criteria,
                site=site,
                unit=unit,
                search_group=search_group,
                remember_site=False,
            )
        )
    return saved


def update_status(referral_id: str, status: str, note: str | None = None) -> dict | None:
    if status not in STATUSES:
        return None
    board = _load_local()
    found = None
    for row in board.get("referrals", []):
        if row.get("id") == referral_id:
            row["status"] = status
            row["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if note is not None:
                row["note"] = note.strip()[:240]
            found = row
            break
    if found:
        _save_local(board)
        _try_update_sheet(found)
    return found


def _sheet_client():
    try:
        import os
        import json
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
                creds_dict = json.loads(raw)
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


def _referral_worksheet():
    spreadsheet = _sheet_client()
    if not spreadsheet:
        return None
    try:
        import gspread

        try:
            return spreadsheet.worksheet("Referral_Board")
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title="Referral_Board", rows=1000, cols=len(BOARD_HEADERS))
            ws.append_row(BOARD_HEADERS)
            return ws
    except Exception:
        return None


def _try_append_sheet(row: dict) -> None:
    ws = _referral_worksheet()
    if not ws:
        return
    try:
        ws.append_row([row.get(h, "") for h in BOARD_HEADERS])
    except Exception:
        return


def _try_update_sheet(row: dict) -> None:
    ws = _referral_worksheet()
    if not ws:
        return
    try:
        cells = ws.findall(row.get("id", ""))
        if not cells:
            _try_append_sheet(row)
            return
        sheet_row = cells[0].row
        ws.update(f"A{sheet_row}:L{sheet_row}", [[row.get(h, "") for h in BOARD_HEADERS]])
    except Exception:
        return
