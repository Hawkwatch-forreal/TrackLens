import json
import sqlite3

import pandas as pd
import streamlit as st

from .evidence import PILOT_DIR
from .pilot_data import export_csv, import_csvs, load_records


def show_pilot(db, *, folder=PILOT_DIR, allow_import=True, title="Real-world pilot"):
    slug = title.lower().replace(" ", "-")
    if allow_import:
        with st.expander("Import audit results from CSV"):
            files = st.file_uploader("Full TrackLens pilot exports", type=["csv"], accept_multiple_files=True)
            if st.button("Import sessions", disabled=not files):
                try:
                    added = import_csvs(db, [file.getvalue() for file in files])
                    st.success(f"Imported {added} new sessions.")
                except (ValueError, KeyError, sqlite3.Error) as exc:
                    st.error(str(exc))
    records = load_records(db)
    if not records:
        return False

    st.header(title)
    summaries = [r for r in records if r["record_type"] == "session"]
    frame = pd.DataFrame(summaries)
    frame["reviewed_outcome"] = frame["outcome"].mask(frame["verification"].eq("ui_dismissed"), "inconclusive")
    st.dataframe(frame.reindex(columns=["company", "scenario", "run_kind", "reviewed_outcome", "http_status",
                                        "consent_status", "verification", "product_outcome", "error", "started_at"]),
                 hide_index=True)
    by_id = {r["session_id"]: r for r in summaries}
    def label(session_id):
        row = by_id[session_id]
        return f"{row['company']} · {row['scenario']} · {row['run_kind']} · {row['started_at']}"
    selected = st.selectbox("Session evidence", list(by_id), format_func=label, key=f"{title}_evidence")
    details = [r for r in records if r["session_id"] == selected]
    for title, kinds in (("Pages and consent controls", {"banner", "navigation", "limitation", "cmp_state", "control_state"}),
                         ("Sanitized network evidence", {"request"}),
                         ("Consent and commerce data layer", {"data_layer"}),
                         ("Cookie metadata", {"cookie"})):
        with st.expander(title):
            evidence = [r for r in details if r["record_type"] in kinds]
            if evidence:
                st.dataframe(pd.DataFrame(evidence).drop(columns=[
                    "company", "scenario", "run_kind", "session_id", "locale", "timezone", "browser_version",
                    "navigation_timeout_ms", "consent_timeout_ms", "observation_ms"], errors="ignore"), hide_index=True)
            else:
                st.caption("No matching evidence in this session.")
    with st.expander("Screenshots"):
        for row in details:
            if row["record_type"] != "screenshot":
                continue
            path = (folder / row["screenshot"]).resolve()
            if path.is_relative_to((folder / "screenshots").resolve()) and path.suffix == ".png" and path.is_file():
                st.image(str(path), caption=f"{row['page']} · {row['checkpoint']}")
            else:
                st.caption("Screenshot file unavailable locally.")
    st.download_button("Export evidence CSV", export_csv(records), f"{slug}.csv", "text/csv", key=f"{slug}-csv")
    st.download_button("Export evidence JSON", json.dumps(records, ensure_ascii=False, indent=2),
                       f"{slug}.json", "application/json", key=f"{slug}-json")
    return True

