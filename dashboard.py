import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import streamlit as st
import pandas as pd

from tracklens.storage import DEFAULT_DB, read_dataset
from tracklens.pilot_ui import show_pilot
from tracklens.pilot_data import export_csv, import_reviewed_targets
from tracklens.research import AUDITOR_VERSION, RESEARCH_DB, RESEARCH_FIELDS, VALIDATION_DB, read_research, summarize_research


st.set_page_config(page_title="TrackLens", layout="wide")
st.title("TrackLens")

database = Path(os.environ.get("TRACKLENS_DB", DEFAULT_DB))
if database == DEFAULT_DB:
    with st.expander("Research queue"):
        st.caption(f"Auditor {AUDITOR_VERSION}")
        files = st.file_uploader("Reviewed homepage CSV files", type=["csv"], accept_multiple_files=True)
        st.caption("Use url, access, policy_url and reviewed_on. URL-only entries await review.")
        if st.button("Stage websites", disabled=not files):
            try:
                added = import_reviewed_targets(RESEARCH_DB, [file.getvalue() for file in files])
                st.success(f"Staged or updated {added} websites.")
            except (ValueError, sqlite3.Error) as exc:
                st.error(str(exc))
        targets, records = read_research(RESEARCH_DB)
        if targets:
            scope = st.radio("Research level", ("A", "B"), horizontal=True)
            shown = [r for r in records if scope == "B" or r.get("research_level") == "A"]
            st.dataframe(pd.DataFrame(summarize_research(targets, shown, scope)), hide_index=True)
        if records:
            st.download_button("Research CSV", export_csv(records, RESEARCH_FIELDS), "research.csv", "text/csv")
            st.download_button("Research JSON", json.dumps(records, ensure_ascii=False, indent=2),
                               "research.json", "application/json")
    if VALIDATION_DB.is_file():
        show_pilot(VALIDATION_DB, folder=VALIDATION_DB.parent, allow_import=False, title="Auditor validation")
    panel_db = VALIDATION_DB.parent / "research" / "tracklens.sqlite3"
    panel_targets, panel_records = read_research(panel_db, version="3.0.0")
    if panel_records:
        with st.expander("Five-site validation panel"):
            st.dataframe(pd.DataFrame(summarize_research(panel_targets, panel_records)), hide_index=True)
has_pilot = show_pilot(database)
if database.is_file():
    with closing(sqlite3.connect(database)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='audits'").fetchone():
            if not has_pilot:
                st.info("The website list is saved. No audits have been collected in this database.")
            st.stop()
if not database.is_file():
    st.info("Run a single-page audit to populate the dashboard.")
    st.stop()

try:
    scenarios = read_dataset(database, "scenarios")
    audits = scenarios.drop_duplicates("audit_id").set_index("audit_id")
    if audits.empty:
        st.info("Run a single-page audit to populate the dashboard.")
        st.stop()

    audit = st.selectbox(
        "Audit",
        audits.index,
        format_func=lambda audit_id: (
            f"{audits.at[audit_id, 'target_origin']} · {audits.at[audit_id, 'started_at']} · {audit_id}"
        ),
    )
    selected = scenarios[scenarios["audit_id"] == audit]
    requests = read_dataset(database, "requests", int(audit))
    cookies = read_dataset(database, "cookies", int(audit))
except sqlite3.Error:
    st.error("TrackLens could not read the audit database.")
    st.stop()

st.subheader("Consent scenarios")
st.dataframe(
    selected[["scenario", "consent_status", "consent_route", "http_status", "error", "final_origin"]],
    hide_index=True,
)

st.subheader("Tracking requests")
if requests.empty:
    st.info("The audit observed no requests matching the tracking catalog.")
else:
    comparison = requests.pivot_table(
        index=["vendor", "signal", "phase"], columns="scenario",
        values="count", aggfunc="sum",
    ).reindex(columns=selected["scenario"].tolist())
    st.dataframe(comparison.reset_index(), hide_index=True)
    st.caption("Blank cells indicate that no matching request was recorded. Check scenario status before comparing.")

st.subheader("Cookie snapshots")
st.dataframe(
    cookies[["scenario", "phase", "name", "domain", "http_only", "secure", "same_site",
             "persistent", "partitioned", "count"]],
    hide_index=True,
)

for name, frame in (("Scenarios", selected), ("Tracking requests", requests), ("Cookies", cookies)):
    st.download_button(
        f"Download {name.lower()} CSV",
        frame.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"tracklens-{audit}-{name.lower().replace(' ', '-')}.csv",
        mime="text/csv",
    )
