# © 2025 HEAL-AI. All Rights Reserved.
"""Care Team referral board, designed to hold no patient identifiers.

What is stored per referral: a random referral code, coarse location (first 3 ZIP digits),
month (not day), need category, chosen eligibility chips, resource name, site/unit, status,
and for outcomes the number of days it took plus a reason picked from a fixed list.
No names, MRNs, dates of birth, phone numbers or free-text notes.

Dates: while a referral is open, the day it was opened is kept so the board can flag
follow-ups and measure days-to-outcome. Once the referral closes (or after 90 days without
an update) that date is erased and only the day count is kept.

The link between a referral code and a patient lives only in the hospital's own record
(staff write the code in the chart); this app never learns who the patient is.

Storage: a "Referrals" tab in the Care Team Google Sheet (CARE_TEAM_SHEET_ID, else
GOOGLE_SHEET_ID) when credentials are set, plus a "<tab> Summary" tab with live formulas;
otherwise a local JSON file (for local development; wiped on Render redeploys).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from datetime import date, datetime
from pathlib import Path

from utils.resource_search import CATEGORIES, COVERAGE_OPTIONS, POPULATION_OPTIONS

STATUSES = [
    "List given",
    "Reached org",
    "Patient connected",
    "Not connected",
    "Unknown",
]
OUTCOME_STATUSES = ("Patient connected", "Not connected")

NOT_CONNECTED_REASONS = [
    "Couldn't reach the organization",
    "Waitlist / no capacity",
    "Not eligible",
    "Cost",
    "Transportation",
    "Language barrier",
    "Patient declined",
    "Listing was wrong or closed",
    "Lost to follow-up",
    "Other",
]
STALE_REASON = "No update after 90 days"

FOLLOW_UP_DAYS = 7
OVERDUE_DAYS = 14
STALE_DAYS = 90

BOARD_HEADERS = [
    "id",              # A
    "referral_code",   # B
    "month",           # C
    "updated_month",   # D
    "site",            # E
    "unit",            # F
    "zip3",            # G
    "category",        # H
    "resource_name",   # I
    "status",          # J
    "criteria",        # K
    "opened",          # L  exact day, only while the referral is open
    "outcome_day",     # M  days from opened to this organization's outcome
    "outcome_reason",  # N  pick-list reason when not connected
]

SHEET_TAB = os.getenv("REFERRAL_SHEET_TAB", "Referrals")
SUMMARY_TAB = f"{SHEET_TAB} Summary"

ROOT = Path(__file__).resolve().parent.parent
LOCAL_PATH = ROOT / "data" / "referral_board.json"

# No 0/O/1/I/L so codes are easy to read aloud and copy by hand.
_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


class IdentifierError(ValueError):
    """Raised when text looks like it may contain a patient identifier."""


# ---------------------------------------------------------------- de-identification

_IDENTIFIER_PATTERNS = [
    (re.compile(r"\d{5,}"), "long numbers (MRN, account or ZIP)"),
    (re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b"), "dates"),
    (re.compile(r"\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}"), "phone numbers"),
    (re.compile(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", re.I), "email addresses"),
    (re.compile(r"\b(?:mrn|dob|ssn)\b|\b(?:mr|mrs|ms)\.\s", re.I), "patient references"),
]


def check_no_identifiers(label: str, text: str) -> str:
    text = (text or "").strip()
    for pattern, what in _IDENTIFIER_PATTERNS:
        if pattern.search(text):
            raise IdentifierError(f"{label} looks like it contains {what}. Use a site or unit name only.")
    return text[:60]


def new_referral_code() -> str:
    return "HA-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(5))


def _zip3(zip_code: str) -> str:
    digits = re.sub(r"\D", "", zip_code or "")
    return f"{digits[:3]}xx" if len(digits) >= 3 else ""


def _clean_criteria(criteria: str) -> str:
    allowed = set(POPULATION_OPTIONS) | set(COVERAGE_OPTIONS)
    parts = [p.strip() for p in (criteria or "").split(";")]
    return "; ".join(p for p in parts if p in allowed)


def _month() -> str:
    return datetime.now().strftime("%Y-%m")


def _days_since(opened: str) -> int | None:
    try:
        return (date.today() - date.fromisoformat(str(opened))).days
    except ValueError:
        return None


def _group_closed(rows: list[dict]) -> bool:
    statuses = [r.get("status") for r in rows]
    return "Patient connected" in statuses or all(s == "Not connected" for s in statuses)


# ---------------------------------------------------------------- storage backends


def _normalize(row: dict) -> dict:
    out = {h: row.get(h, "") for h in BOARD_HEADERS}
    out["outcome_day"] = "" if out["outcome_day"] in ("", None) else int(out["outcome_day"])
    return out


class _LocalStore:
    def all(self) -> list[dict]:
        if not LOCAL_PATH.exists():
            return []
        try:
            rows = json.loads(LOCAL_PATH.read_text()).get("referrals", [])
        except Exception:
            return []
        # Rows from the old format (with notes / full ZIP / exact dates) are not shown.
        return [_normalize(r) for r in rows if r.get("referral_code")]

    def _write(self, rows: list[dict]) -> None:
        LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOCAL_PATH.write_text(json.dumps({"referrals": rows}, indent=2))

    def append(self, new_rows: list[dict]) -> None:
        self._write(self.all() + new_rows)

    def update_many(self, changed: list[dict]) -> None:
        by_id = {r["id"]: r for r in changed}
        self._write([by_id.get(r["id"], r) for r in self.all()])


class _SheetStore:
    def __init__(self, worksheet):
        self.ws = worksheet

    def all(self) -> list[dict]:
        records = self.ws.get_all_records(expected_headers=BOARD_HEADERS, default_blank="")
        return [_normalize(r) for r in records]

    def append(self, new_rows: list[dict]) -> None:
        self.ws.append_rows(
            [[r.get(h, "") for h in BOARD_HEADERS] for r in new_rows],
            value_input_option="RAW",
        )

    def update_many(self, changed: list[dict]) -> None:
        ids = self.ws.col_values(1)
        last_col = _col_letter(len(BOARD_HEADERS))
        batch = []
        for row in changed:
            if row["id"] in ids:
                n = ids.index(row["id"]) + 1
                batch.append({"range": f"A{n}:{last_col}{n}", "values": [[row.get(h, "") for h in BOARD_HEADERS]]})
        if batch:
            self.ws.batch_update(batch, value_input_option="RAW")


def _col_letter(n: int) -> str:
    return chr(ord("A") + n - 1)


def _summary_formulas(tab: str) -> list[tuple[str, list[list[str]]]]:
    """Cells for the summary tab. Each block sits in its own columns so results can spill."""
    t = f"'{tab}'"
    code, month, site, unit, zip3, need, status, opened, days, reason = (
        f"{t}!B2:B", f"{t}!C2:C", f"{t}!E2:E", f"{t}!F2:F", f"{t}!G2:G",
        f"{t}!H2:H", f"{t}!J2:J", f"{t}!L2:L", f"{t}!M2:M", f"{t}!N2:N",
    )
    connected_codes = f'UNIQUE(FILTER({code},{status}="Patient connected"))'
    # A referral keeps its open date only while it is open, so "open" = has an open date.
    open_codes = f'UNIQUE(FILTER({code},{opened}<>""))'

    def by(col: str, label: str) -> str:
        return (
            f'=IFERROR(QUERY(UNIQUE(ARRAYFORMULA({{{code},{col}}})),"select Col2, count(Col1) where Col1 is not null '
            f"group by Col2 order by count(Col1) desc label Col2 '{label}', count(Col1) 'Referrals'\",0),\"No data yet\")"
        )

    return [
        ("A1", [
            ["HEAL-AI Care Team summary (updates live; do not edit)", ""],
            ["Referrals (one per referral code)", f"=COUNTUNIQUE({code})"],
            ["Organizations listed", f"=COUNTA({code})"],
            ["Referrals with a patient connected", f"=IFERROR(COUNTA({connected_codes}),0)"],
            ["Connection rate", "=IFERROR(B4/B2,0)"],
            ["Referrals closed (connected, not connected or expired)", "=B2-B10"],
            ["Median days to connect", f'=IFERROR(MEDIAN(FILTER({days},{status}="Patient connected",{days}<>"")),"")'],
            ["Connected within 7 days", f'=IFERROR(COUNTIFS({status},"Patient connected",{days},"<=7")/COUNTIF({status},"Patient connected"),"")'],
            ["Organizations marked not connected", f'=COUNTIF({status},"Not connected")'],
            ["Still open", f"=IFERROR(COUNTA({open_codes}),0)"],
        ]),
        ("D1", [[by(need, "Need")]]),
        ("G1", [[by(zip3, "Area (ZIP3)")]]),
        ("J1", [[by(f'{site}&" · "&{unit}', "Site · unit")]]),
        ("M1", [[by(month, "Month")]]),
        ("P1", [[
            f'=IFERROR(QUERY({{{status},{reason}}},"select Col2, count(Col1) where Col1 = \'Not connected\' '
            f"group by Col2 order by count(Col1) desc label Col2 'Why not connected', count(Col1) 'Organizations'\",0),\"No data yet\")"
        ]]),
        ("S1", [[
            f'=IFERROR(QUERY(UNIQUE(FILTER({{{code},{need}}},{status}="Patient connected")),"select Col2, count(Col1) '
            f"group by Col2 order by count(Col1) desc label Col2 'Need', count(Col1) 'Connected'\",0),\"No data yet\")"
        ]]),
    ]


def _ensure_summary(spreadsheet) -> None:
    import gspread

    try:
        spreadsheet.worksheet(SUMMARY_TAB)
        return  # exists already; never overwrite edits
    except gspread.WorksheetNotFound:
        pass
    ws = spreadsheet.add_worksheet(title=SUMMARY_TAB, rows=200, cols=22)
    ws.batch_update(
        [{"range": rng, "values": vals} for rng, vals in _summary_formulas(SHEET_TAB)],
        value_input_option="USER_ENTERED",
    )
    ws.format("B5", {"numberFormat": {"type": "PERCENT", "pattern": "0%"}})
    ws.format("B8", {"numberFormat": {"type": "PERCENT", "pattern": "0%"}})
    ws.format("A1", {"textFormat": {"bold": True}})


_sheet_store = None


def _open_sheet_store():
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    try:
        import gspread
        from oauth2client.service_account import ServiceAccountCredentials

        creds_dict = json.loads(raw)
        if creds_dict.get("project_id") == "your-project-id":
            return None
        scope = [
            "https://spreadsheets.google.com/feeds",
            "https://www.googleapis.com/auth/drive",
        ]
        client = gspread.authorize(ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, scope))
        # A separate Care Team spreadsheet if set, so it can be shared apart from the search log.
        sheet_id = os.getenv("CARE_TEAM_SHEET_ID") or os.getenv("GOOGLE_SHEET_ID")
        spreadsheet = client.open_by_key(sheet_id) if sheet_id else client.open(
            os.getenv("GOOGLE_SHEET_NAME", "Search_Log")
        )
        try:
            ws = spreadsheet.worksheet(SHEET_TAB)
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=SHEET_TAB, rows=1000, cols=len(BOARD_HEADERS))
        header = ws.row_values(1)
        if header != BOARD_HEADERS:
            if header and header != BOARD_HEADERS[: len(header)]:
                raise RuntimeError(f"Tab '{SHEET_TAB}' has unexpected headers: {header}")
            # New tab, or an older version of the board: write the current header row.
            ws.update(range_name="A1", values=[BOARD_HEADERS])
        try:
            _ensure_summary(spreadsheet)
        except Exception as e:
            print(f"⚠️  Could not create summary tab: {e}")
        print(f"✅ Referral board using Google Sheet tab '{SHEET_TAB}'")
        return _SheetStore(ws)
    except Exception as e:
        print(f"⚠️  Referral board falling back to local file: {e}")
        return None


def _store():
    global _sheet_store
    if _sheet_store is None:
        _sheet_store = _open_sheet_store() or False
    return _sheet_store or _LocalStore()


def storage_label() -> str:
    return "google_sheet" if isinstance(_store(), _SheetStore) else "local_file"


# ---------------------------------------------------------------- lifecycle


def _close_group(rows: list[dict]) -> None:
    """Erase the exact open date once a referral is finished; only day counts remain."""
    for r in rows:
        r["opened"] = ""


def _expire_stale(rows: list[dict]) -> list[dict]:
    """Referrals open for 90+ days are closed as Unknown and their date erased."""
    changed: list[dict] = []
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["referral_code"], []).append(r)
    for items in groups.values():
        opened = next((r["opened"] for r in items if r.get("opened")), "")
        age = _days_since(opened) if opened else None
        if age is None or age < STALE_DAYS:
            continue
        for r in items:
            if r["status"] not in OUTCOME_STATUSES:
                r["status"] = "Unknown"
                r["outcome_reason"] = STALE_REASON
                r["updated_month"] = _month()
        _close_group(items)
        changed.extend(items)
    return changed


# ---------------------------------------------------------------- public API


def list_referrals(site: str = "", unit: str = "", scope: str = "all") -> list[dict]:
    store = _store()
    rows = store.all()
    stale = _expire_stale(rows)
    if stale:
        store.update_many(stale)
    for r in rows:
        r["age_days"] = _days_since(r["opened"]) if r.get("opened") else None
    rows.reverse()  # newest first
    if scope == "mine" and (site or unit):
        site_key = (site or "").casefold()
        unit_key = (unit or "").casefold()
        rows = [
            r
            for r in rows
            if (not site_key or str(r.get("site", "")).casefold() == site_key)
            and (not unit_key or str(r.get("unit", "")).casefold() == unit_key)
        ]
    return rows


def save_referrals_batch(
    zip_code: str,
    category: str,
    resource_names: list[str],
    criteria: str = "",
    site: str = "",
    unit: str = "",
    note: str = "",  # accepted for older callers; never stored
    **_ignored,
) -> tuple[str, list[dict]]:
    """Save one search's chosen resources under a single new referral code.

    Raises IdentifierError if site/unit look like they contain identifiers.
    """
    from utils.workspace_vocab import remember_workspace

    site = check_no_identifiers("Site", site)
    unit = check_no_identifiers("Unit", unit)
    site, unit = remember_workspace(site, unit)

    code = new_referral_code()
    month = _month()
    today = date.today().isoformat()
    rows = [
        {
            "id": f"R-{uuid.uuid4().hex[:8]}",
            "referral_code": code,
            "month": month,
            "updated_month": month,
            "site": site,
            "unit": unit,
            "zip3": _zip3(zip_code),
            "category": category if category in CATEGORIES else "Other",
            "resource_name": name.strip()[:120],
            "status": "List given",
            "criteria": _clean_criteria(criteria),
            "opened": today,
            "outcome_day": "",
            "outcome_reason": "",
        }
        for name in resource_names
        if name and name.strip()
    ]
    if rows:
        _store().append(rows)
    return code, rows


def update_status(referral_id: str, status: str, reason: str = "") -> dict | None:
    """Set one organization's status. Returns the updated row, or None if not found/invalid."""
    if status not in STATUSES:
        return None
    if status == "Not connected":
        reason = reason if reason in NOT_CONNECTED_REASONS else ""
    else:
        reason = ""
    store = _store()
    rows = store.all()
    row = next((r for r in rows if r["id"] == referral_id), None)
    if not row:
        return None
    group = [r for r in rows if r["referral_code"] == row["referral_code"]]

    row["status"] = status
    row["outcome_reason"] = reason
    row["updated_month"] = _month()
    if status in OUTCOME_STATUSES:
        if row.get("opened"):
            row["outcome_day"] = _days_since(row["opened"])
    else:
        row["outcome_day"] = ""
    if _group_closed(group):
        _close_group(group)
    store.update_many(group)
    return row
