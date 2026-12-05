# © 2025 HEAL-AI. All Rights Reserved.
# Community Resource Finder Application

from datetime import datetime
import html
import os
import sys

import streamlit as st

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.referral_board import STATUSES, list_referrals, save_referrals_batch, update_status
from utils.resource_search import (
    CATEGORIES,
    COVERAGE_OPTIONS,
    LANGUAGES,
    POPULATION_OPTIONS,
    append_search_results,
    build_prompt,
    fetch_resources,
    format_constraints,
    get_resources_from_gpt,
    is_no_more_results,
    parse_resource_names,
)
from utils.workspace_vocab import list_sites, list_units, remember_workspace, normalize_label

st.set_page_config(page_title="Community Resource Finder | HEAL-AI", page_icon="🔍", layout="centered")

st.markdown(
    """
<style>
    .block-container {
        padding-top: 2rem;
        padding-bottom: 2rem;
        padding-left: 1.5rem;
        padding-right: 1.5rem;
        max-width: 900px;
    }
    .app-header {text-align: center; margin: 0 0 1.5rem 0; padding: 1.5rem; background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); border-radius: 10px; color: white;}
    .app-header h1 {color: white; font-weight: 600; margin: 0 0 0.5rem 0; font-size: 1.8rem;}
    .app-header p {color: rgba(255,255,255,0.95); margin: 0;}
    .card {background: #f7f9fc; padding: 2rem; border-radius: 12px; box-shadow: 0 2px 6px rgba(0,0,0,0.1); border: 1px solid #d0d4da; margin: 1rem 0;}
    .stButton > button {background: #667eea; color: white; border-radius: 6px; padding: 0.5rem 1rem;}
    .back-link {margin: 0 0 1rem 0;}
    .back-link a {color: #667eea; text-decoration: none; font-weight: 500;}
    .hint {color: #556; font-size: 0.9rem; margin: 0 0 1rem 0; line-height: 1.5;}
    .field-label {color: #31333f; font-size: 0.95rem; font-weight: 600; margin: 0 0 0.35rem 0;}
    .workspace-banner {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 1rem;
        margin: 0 0 1rem 0;
        padding: 0.85rem 1rem;
        border-radius: 8px;
        background: rgba(102, 126, 234, 0.12);
        border: 1px solid rgba(102, 126, 234, 0.28);
    }
    .workspace-banner strong {color: #31333f;}
    div[data-testid="stTabs"] {margin-bottom: 1rem;}
    div[data-testid="column"] {padding: 0 0.35rem;}
    div[data-testid="stForm"] {
        border: 1px solid #d8dce3;
        border-radius: 12px;
        padding: 1.25rem 1.25rem 0.75rem 1.25rem;
        margin-bottom: 1.5rem;
        background: #fafbfd;
    }
    div[data-testid="stForm"] .field-label {margin-top: 0.35rem;}
    div[data-testid="stForm"] div[data-testid="stCheckbox"] label p {
        font-size: 0.92rem;
        line-height: 1.35rem;
    }
    div[data-testid="stFormSubmitButton"] > button {
        width: 100%;
        margin-top: 0.5rem;
        margin-bottom: 0.25rem;
    }
    .care-panel-block {
        margin-bottom: 1.25rem;
    }
    .save-panel {
        border: 1px solid #d8dce3;
        border-radius: 12px;
        padding: 1.25rem;
        margin: 1rem 0 1.5rem 0;
        background: #fafbfd;
    }
    .save-panel .field-label {margin-top: 0.75rem;}
</style>
""",
    unsafe_allow_html=True,
)

st.markdown('<div class="back-link"><a href="/">← Back to HEAL-AI Home</a></div>', unsafe_allow_html=True)
st.markdown(
    """<div class="app-header"><h1>🔍 Community Resource Finder</h1><p>Find verified local help near you</p></div>""",
    unsafe_allow_html=True,
)

try:
    import gspread
    from oauth2client.service_account import ServiceAccountCredentials

    def record_search(zip_code, category, language="English", mode="Quick Find", criteria=""):
        scope = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
        creds = ServiceAccountCredentials.from_json_keyfile_dict(st.secrets["google_service_account"], scope)
        client = gspread.authorize(creds)
        sheet = client.open("Search_Log").sheet1
        sheet.append_row(
            [
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                zip_code,
                category,
                language,
                mode,
                criteria,
            ]
        )

    LOGGING_ENABLED = True
except Exception:
    LOGGING_ENABLED = False


def _care_team_pin() -> str:
    try:
        return str(st.secrets.get("care_team_pin", "careteam"))
    except Exception:
        return "careteam"


def _care_search_defaults() -> None:
    st.session_state.setdefault("care_results", None)
    st.session_state.setdefault("care_known_names", [])
    st.session_state.setdefault("care_search_id", "")
    st.session_state.setdefault("care_no_more", False)
    st.session_state.setdefault("care_more_note", "")


def chip_checkboxes_in_form(label: str, options: list[str], key_prefix: str) -> list[str]:
    st.markdown(f"<p class='field-label'>{label}</p>", unsafe_allow_html=True)
    selected: list[str] = []
    cols = st.columns(2)
    for i, opt in enumerate(options):
        with cols[i % 2]:
            if st.checkbox(opt, key=f"{key_prefix}_{i}"):
                selected.append(opt)
    return selected


def run_care_search(
    category: str,
    zip_code: str,
    language: str,
    population: list[str],
    coverage: list[str],
    *,
    more: bool = False,
) -> None:
    constraints = format_constraints(population, coverage)
    known = list(st.session_state.get("care_known_names", []))
    prompt = build_prompt(
        category,
        zip_code,
        constraints,
        language,
        count=5,
        exclude_orgs=known if more else None,
    )
    result = fetch_resources(prompt)
    if more:
        combined, got_new = append_search_results(st.session_state.care_results or "", result)
        if got_new:
            st.session_state.care_results = combined
            st.session_state.care_known_names = parse_resource_names(combined)
            st.session_state.care_no_more = False
            st.session_state.care_more_note = ""
        else:
            st.session_state.care_no_more = True
            st.session_state.care_more_note = (
                "No additional verified local services found for this search. "
                "The model did not add made-up organizations."
            )
    else:
        st.session_state.care_results = result
        st.session_state.care_known_names = parse_resource_names(result)
        st.session_state.care_search_id = datetime.now().strftime("%H%M%S")
        st.session_state.care_no_more = is_no_more_results(result)
        st.session_state.care_more_note = ""
    st.session_state.care_zip_saved = zip_code.strip()
    st.session_state.care_cat_saved = category
    st.session_state.care_criteria_saved = constraints or ""
    st.session_state.care_language_saved = language
    st.session_state.care_pop_saved = population
    st.session_state.care_cov_saved = coverage


def render_results(text: str) -> None:
    safe = (text or "").replace("\n", "<br>")
    st.markdown(f"<div class='card'>{safe}</div>", unsafe_allow_html=True)


def chip_checkboxes(label: str, options: list[str], key_prefix: str) -> list[str]:
    return chip_checkboxes_in_form(label, options, key_prefix)


quick_tab, care_tab = st.tabs(["Quick Find", "Care Team"])

# --- Quick Find: same ZIP + category flow as the public tool ---
with quick_tab:
    st.markdown(
        "<p class='hint'>Simple lookup for patients, bedside, or anyone who needs something fast.</p>",
        unsafe_allow_html=True,
    )
    category = st.selectbox("What type of help are you looking for?", CATEGORIES, key="quick_category")
    zip_code = st.text_input("Enter ZIP Code", placeholder="e.g. 14201", key="quick_zip")
    language = st.selectbox("Language", LANGUAGES, key="quick_language")

    if "quick_results" not in st.session_state:
        st.session_state.quick_results = None
    if "quick_feedback" not in st.session_state:
        st.session_state.quick_feedback = False

    if st.button("Find Resources", key="quick_find"):
        if not zip_code.strip():
            st.error("Please enter a ZIP code.")
        else:
            with st.spinner("Searching..."):
                try:
                    if LOGGING_ENABLED:
                        record_search(zip_code, category, language=language, mode="Quick Find")
                    st.session_state.quick_results = get_resources_from_gpt(
                        build_prompt(category, zip_code, language=language)
                    )
                    st.session_state.quick_feedback = True
                except Exception as e:
                    st.error(str(e))

    if st.session_state.quick_results:
        render_results(st.session_state.quick_results)
        if st.session_state.quick_feedback:
            st.selectbox("Which resource (1-5) did you use?", ["1", "2", "3", "4", "5"], key="resource_select")
            col1, col2 = st.columns(2)
            with col1:
                if st.button("👍 Helpful", key="helpful_btn"):
                    st.success("Thanks!")
                    st.session_state.quick_feedback = False
            with col2:
                if st.button("👎 Not Helpful", key="not_helpful_btn"):
                    st.info("Thanks!")
                    st.session_state.quick_feedback = False

# --- Care Team: PIN, guided search, originator board ---
with care_tab:
    if "care_unlocked" not in st.session_state:
        st.session_state.care_unlocked = False

    if not st.session_state.care_unlocked:
        st.markdown(
            "<p class='hint'>For social workers and care managers. This tab is PIN-protected so the public Quick Find stays simple.</p>",
            unsafe_allow_html=True,
        )
        pin = st.text_input("Care Team PIN", type="password", key="care_pin_input")
        if st.button("Unlock", key="care_unlock"):
            if pin == _care_team_pin():
                st.session_state.care_unlocked = True
                st.rerun()
            else:
                st.error("That PIN didn’t match.")
        st.caption("Local demo PIN is in `.streamlit/secrets.toml` as `care_team_pin` (default: careteam).")
    else:
        if "care_workspace_ready" not in st.session_state:
            st.session_state.care_workspace_ready = False

        if not st.session_state.care_workspace_ready:
            st.subheader("Set your workspace")
            st.markdown(
                "<p class='hint'>Where are you working today? Type freely — new sites and units are saved for quick pick next time. No patient identifiers.</p>",
                unsafe_allow_html=True,
            )
            sites = list_sites()
            units = list_units()
            if sites:
                pick_site = st.selectbox("Pick a recent site (optional)", [""] + sites, key="site_pick")
            else:
                pick_site = ""
            site_val = st.text_input(
                "Site / organization",
                value=pick_site or st.session_state.get("care_site", ""),
                placeholder="e.g. ECMC, Friends of Night People",
                key="care_site_draft",
            )
            if units:
                pick_unit = st.selectbox("Pick a recent unit (optional)", [""] + units, key="unit_pick")
            else:
                pick_unit = ""
            unit_val = st.text_input(
                "Unit / floor / team",
                value=pick_unit or st.session_state.get("care_unit", ""),
                placeholder="e.g. Floor 6, ED social work",
                key="care_unit_draft",
            )
            if st.button("Start Care Team session", key="care_workspace_save"):
                site = normalize_label(site_val)
                unit = normalize_label(unit_val)
                if not site and not unit:
                    st.error("Enter at least a site or unit so your referrals land on the right list.")
                else:
                    remember_workspace(site, unit)
                    st.session_state.care_site = site
                    st.session_state.care_unit = unit
                    st.session_state.care_workspace_ready = True
                    st.rerun()
        else:
            site = st.session_state.get("care_site", "")
            unit = st.session_state.get("care_unit", "")
            label = " · ".join([html.escape(p) for p in [site, unit] if p]) or "Workspace not set"
            st.markdown(
                f'<div class="workspace-banner"><span><strong>Working as:</strong> {label}</span></div>',
                unsafe_allow_html=True,
            )
            if st.button("Change workspace", key="care_workspace_change"):
                st.session_state.care_workspace_ready = False
                st.rerun()

            st.markdown(
                "<p class='hint'>Narrower search for a specific person, then your site’s referral list. Do not enter names, MRNs, or dates of birth.</p>",
                unsafe_allow_html=True,
            )
            _care_search_defaults()

            with st.form("care_search_form", clear_on_submit=False):
                care_category = st.selectbox("Need", CATEGORIES, key="care_category")
                care_zip = st.text_input("ZIP code", placeholder="e.g. 14203", key="care_zip")
                care_language = st.selectbox("Language", LANGUAGES, key="care_language")
                population = chip_checkboxes(
                    "Population / clinical context (optional)",
                    POPULATION_OPTIONS,
                    "care_pop",
                )
                coverage = chip_checkboxes(
                    "Coverage (optional)",
                    COVERAGE_OPTIONS,
                    "care_cov",
                )
                find_clicked = st.form_submit_button("Find matching resources", type="primary")

            if find_clicked:
                if not care_zip.strip():
                    st.error("Please enter a ZIP code.")
                else:
                    with st.spinner("Searching hyperlocal services…"):
                        try:
                            if LOGGING_ENABLED:
                                record_search(
                                    care_zip,
                                    care_category,
                                    language=care_language,
                                    mode="Care Team",
                                    criteria=format_constraints(population, coverage) or "",
                                )
                            run_care_search(
                                care_category,
                                care_zip.strip(),
                                care_language,
                                population,
                                coverage,
                                more=False,
                            )
                        except Exception as e:
                            st.error(str(e))

            if st.session_state.care_results:
                render_results(st.session_state.care_results)
                if st.session_state.care_more_note:
                    st.info(st.session_state.care_more_note)

                col_more, col_spacer = st.columns([1, 2])
                with col_more:
                    if not st.session_state.care_no_more:
                        if st.button("Search for 5 more", key="care_find_more"):
                            with st.spinner("Looking for additional local services…"):
                                try:
                                    run_care_search(
                                        st.session_state.get("care_cat_saved", care_category),
                                        st.session_state.get("care_zip_saved", care_zip),
                                        st.session_state.get("care_language_saved", care_language),
                                        st.session_state.get("care_pop_saved", []),
                                        st.session_state.get("care_cov_saved", []),
                                        more=True,
                                    )
                                    st.rerun()
                                except Exception as e:
                                    st.error(str(e))

                names = parse_resource_names(st.session_state.care_results)
                st.markdown('<div class="save-panel">', unsafe_allow_html=True)
                st.subheader("Save search to referral board")
                st.caption("Select the resources you are trying for this person. Each becomes one board row linked to this search.")
                selected_names: list[str] = []
                if names:
                    pick_cols = st.columns(2)
                    for i, name in enumerate(names):
                        with pick_cols[i % 2]:
                            if st.checkbox(name, value=True, key=f"save_res_{st.session_state.care_search_id}_{i}"):
                                selected_names.append(name)
                else:
                    st.warning("Could not parse resource names from the list. Type them below, one per line.")
                    manual = st.text_area("Resources (one per line)", key="care_manual_resources", height=100)
                    selected_names = [ln.strip() for ln in (manual or "").splitlines() if ln.strip()]
                note = st.text_input("Optional note for this search (no patient identifiers)", key="care_note")
                if st.button("Save selected to board", key="care_save_batch"):
                    if not selected_names:
                        st.error("Select at least one resource to save.")
                    else:
                        rows = save_referrals_batch(
                            zip_code=st.session_state.get("care_zip_saved", care_zip),
                            category=st.session_state.get("care_cat_saved", care_category),
                            resource_names=selected_names,
                            note=note,
                            criteria=st.session_state.get("care_criteria_saved", ""),
                            site=st.session_state.get("care_site", ""),
                            unit=st.session_state.get("care_unit", ""),
                        )
                        group = rows[0].get("search_group", "") if rows else ""
                        st.success(f"Saved {len(rows)} resource(s) to your board ({group}).")
                st.markdown("</div>", unsafe_allow_html=True)

            st.divider()
            st.subheader("Referral board")
            st.caption("You update status. CBOs do not need accounts. Connection is what the care team observed or the patient reported — not a clinical outcome.")
            board_scope = st.radio(
                "Board view",
                ["My list", "All referrals"],
                horizontal=True,
                key="board_scope",
            )
            status_filter = st.selectbox("Status", ["All"] + STATUSES, key="board_filter")
            scope = "mine" if board_scope == "My list" else "all"
            rows = list_referrals(
                site=st.session_state.get("care_site", ""),
                unit=st.session_state.get("care_unit", ""),
                scope=scope,
            )
            if status_filter != "All":
                rows = [r for r in rows if r.get("status") == status_filter]
            if not rows:
                st.info("No referrals saved yet. Run a guided search and tap Save referral.")
            else:
                st.dataframe(
                    [
                        {
                            "ID": r["id"],
                            "Site": r.get("site", ""),
                            "Unit": r.get("unit", ""),
                            "Updated": r.get("updated", ""),
                            "ZIP": r.get("zip", ""),
                            "Need": r.get("category", ""),
                            "Resource": r.get("resource_name", ""),
                            "Group": r.get("search_group", ""),
                            "Status": r.get("status", ""),
                            "Note": r.get("note", ""),
                        }
                        for r in rows
                    ],
                    use_container_width=True,
                    hide_index=True,
                )
                ids = [r["id"] for r in rows]
                pick = st.selectbox("Update this referral", ids, key="board_id")
                new_status = st.selectbox("New status", STATUSES, key="board_status")
                if st.button("Update status", key="board_update"):
                    updated = update_status(pick, new_status)
                    if updated:
                        st.success(f"{updated['id']} → {updated['status']}")
                        st.rerun()
