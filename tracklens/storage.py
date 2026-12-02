import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

from .model import AuditResult


DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "tracklens.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS audits (
    id INTEGER PRIMARY KEY,
    target_origin TEXT NOT NULL,
    started_at TEXT NOT NULL,
    browser_version TEXT NOT NULL,
    locale TEXT NOT NULL,
    timezone TEXT NOT NULL,
    observation_ms INTEGER NOT NULL,
    consent_timeout_ms INTEGER NOT NULL,
    navigation_timeout_ms INTEGER NOT NULL,
    method_version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (
    id INTEGER PRIMARY KEY,
    audit_id INTEGER NOT NULL REFERENCES audits(id),
    scenario TEXT NOT NULL,
    final_origin TEXT,
    http_status INTEGER,
    consent_status TEXT NOT NULL,
    consent_route TEXT,
    error TEXT,
    UNIQUE(audit_id, scenario)
);
CREATE TABLE IF NOT EXISTS tracking_requests (
    scenario_id INTEGER NOT NULL REFERENCES scenarios(id),
    phase TEXT NOT NULL,
    vendor TEXT NOT NULL,
    category TEXT NOT NULL,
    signal TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (scenario_id, phase, vendor, category, signal, resource_type)
);
CREATE TABLE IF NOT EXISTS cookie_snapshots (
    scenario_id INTEGER NOT NULL REFERENCES scenarios(id),
    phase TEXT NOT NULL,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    http_only INTEGER NOT NULL,
    secure INTEGER NOT NULL,
    same_site TEXT NOT NULL,
    persistent INTEGER NOT NULL,
    partitioned INTEGER NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (scenario_id, phase, name, domain, http_only, secure, same_site, persistent, partitioned)
);
"""

_AUDIT_COLUMNS = """
a.id AS audit_id, a.target_origin, a.started_at, a.browser_version, a.locale,
a.timezone, a.observation_ms, a.consent_timeout_ms, a.navigation_timeout_ms, a.method_version
"""
_TABLES = {
    "scenarios": f"""
        SELECT {_AUDIT_COLUMNS}, s.scenario, s.final_origin, s.http_status,
               s.consent_status, s.consent_route, s.error
        FROM audits a JOIN scenarios s ON a.id = s.audit_id
    """,
    "requests": f"""
        SELECT {_AUDIT_COLUMNS}, s.scenario, r.phase, r.vendor, r.category,
               r.signal, r.resource_type, r.count
        FROM audits a JOIN scenarios s ON a.id = s.audit_id
        JOIN tracking_requests r ON s.id = r.scenario_id
    """,
    "cookies": f"""
        SELECT {_AUDIT_COLUMNS}, s.scenario, c.phase, c.name, c.domain,
               c.http_only, c.secure, c.same_site, c.persistent, c.partitioned, c.count
        FROM audits a JOIN scenarios s ON a.id = s.audit_id
        JOIN cookie_snapshots c ON s.id = c.scenario_id
    """,
}
DATASETS = tuple(_TABLES)


def save_audit(database: Path, audit: AuditResult, *, method_version=1, evidence_records=None) -> int:
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)
        audit_id = connection.execute(
            """INSERT INTO audits (
                target_origin, started_at, browser_version, locale, timezone,
                observation_ms, consent_timeout_ms, navigation_timeout_ms, method_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                audit.target_origin, audit.started_at, audit.browser_version,
                audit.locale, audit.timezone, audit.observation_ms, audit.consent_timeout_ms,
                audit.navigation_timeout_ms, method_version,
            ),
        ).lastrowid
        for result in audit.scenarios:
            scenario_id = connection.execute(
                """INSERT INTO scenarios (
                    audit_id, scenario, final_origin, http_status, consent_status, consent_route, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    audit_id, result.scenario, result.final_origin, result.http_status,
                    result.consent_status, result.consent_route, result.error,
                ),
            ).lastrowid
            connection.executemany(
                "INSERT INTO tracking_requests VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (scenario_id, phase, signal.vendor, signal.category, signal.signal,
                     signal.resource_type, count)
                    for (phase, signal), count in result.requests.items()
                ),
            )
            connection.executemany(
                "INSERT INTO cookie_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (scenario_id, phase, cookie.name, cookie.domain, cookie.http_only,
                     cookie.secure, cookie.same_site, cookie.persistent, cookie.partitioned, count)
                    for (phase, cookie), count in result.cookies.items()
                ),
            )
        if evidence_records:
            from .pilot_data import save_records
            save_records(connection, evidence_records)
    return audit_id


def read_dataset(database: Path, dataset: str, audit_id: int | None = None) -> pd.DataFrame:
    query = _TABLES[dataset]
    parameters = ()
    if audit_id is not None:
        query += " WHERE a.id = ?"
        parameters = (audit_id,)
    query += " ORDER BY a.id DESC, s.id"
    database_uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection:
        return pd.read_sql_query(query, connection, params=parameters)
