import csv
import io
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime
from urllib.parse import urlsplit

from .audit import origin_for
from .access import blocked_history, domain_for, public_https

FIELDS = """company scenario session_id run_kind record_type page timestamp started_at url product_url
http_status outcome consent_status consent_route verification product_outcome error checkpoint phase
banner_observed choices screenshot domain vendor category signal resource_type gcs gcd event
consent_command consent_key consent_state name count advertising_cookie secure http_only same_site
persistent partitioned locale timezone browser_version observation_ms consent_timeout_ms navigation_timeout_ms
control_pressed control_highlight control_color enabled_purposes disabled_purposes cmp""".split()
KINDS = {"session", "banner", "navigation", "cookie", "request", "screenshot", "limitation", "data_layer",
         "cmp_state", "control_state"}
TABLE = """CREATE TABLE IF NOT EXISTS pilot_sessions (
    session_id TEXT PRIMARY KEY, records TEXT NOT NULL)"""


def save_records(connection, rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["session_id"], []).append(row)
    connection.execute(TABLE)
    inserted = 0
    for session_id, records in groups.items():
        serialized = json.dumps(records, ensure_ascii=False, sort_keys=True)
        existing = connection.execute("SELECT records FROM pilot_sessions WHERE session_id=?", (session_id,)).fetchone()
        if existing:
            if json.loads(existing[0]) != records:
                raise ValueError("An existing session has different records.")
            continue
        connection.execute("INSERT INTO pilot_sessions VALUES (?,?)", (session_id, serialized))
        inserted += 1
    return inserted


def load_records(db):
    if not db.is_file():
        return []
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_sessions'").fetchone():
            return []
        return [r for (body,) in conn.execute("SELECT records FROM pilot_sessions ORDER BY rowid")
                for r in json.loads(body)]


OUTCOMES = {"successful", "partial", "inconclusive", "failed"}


def export_csv(records, fields=FIELDS):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue().encode("utf-8-sig")


def parse_csv(content):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    if reader.fieldnames not in (FIELDS, FIELDS[:-1]):
        raise ValueError("Select CSV files exported with the full pilot dataset schema.")
    groups = {}
    for raw in reader:
        if None in raw or None in raw.values():
            raise ValueError("Malformed CSV row.")
        row = {k:v for k,v in raw.items() if v != ""}
        if any(value.lstrip().startswith(("=", "+", "-", "@")) for value in row.values()):
            raise ValueError("Formula-like text is not supported in a pilot dataset.")
        if raw["record_type"] not in KINDS or not re.fullmatch(r"[a-f0-9]{32}", raw["session_id"]):
            raise ValueError("Invalid record type or session ID.")
        if raw["scenario"] not in {"accept_all", "reject_all", "no_interaction"} or not raw["company"]:
            raise ValueError("Invalid company or scenario.")
        if raw["run_kind"] not in {"primary", "retest"} or raw["page"] not in {"homepage", "product"}:
            raise ValueError("Invalid run type or page.")
        if raw["record_type"] == "session":
            datetime.fromisoformat(raw["started_at"])
            if raw["outcome"] not in OUTCOMES:
                raise ValueError("Missing or invalid session outcome.")
        if raw["record_type"] == "screenshot" and not re.fullmatch(
            rf"screenshots/{raw['session_id']}/(?:homepage|product)-[a-z]+\.png", raw["screenshot"]
        ):
            raise ValueError("Invalid screenshot reference.")
        datetime.fromisoformat(raw["timestamp"])
        for field in ("http_status", "count", "observation_ms", "navigation_timeout_ms", "consent_timeout_ms",
                      "enabled_purposes", "disabled_purposes"):
            if field in row:
                row[field] = int(row[field])
        for field in ("banner_observed", "advertising_cookie", "secure", "http_only", "persistent", "partitioned",
                      "control_highlight"):
            if field in row:
                if row[field] not in {"True", "False"}:
                    raise ValueError(f"Invalid boolean in {field}.")
                row[field] = row[field] == "True"
        groups.setdefault(raw["session_id"], []).append(row)
    for records in groups.values():
        if sum(r["record_type"] == "session" for r in records) != 1:
            raise ValueError("Each imported session requires exactly one summary row.")
        if len({(r["company"], r["scenario"], r["run_kind"]) for r in records}) != 1:
            raise ValueError("Conflicting session metadata in CSV.")
    if not groups:
        raise ValueError("The CSV is empty.")
    return [r for rows in groups.values() for r in rows]


def import_csvs(db, contents):
    batches = [parse_csv(content) for content in contents]
    db.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        return sum(save_records(conn, rows) for rows in batches)


def import_targets(db, contents):
    targets = set()
    for content in contents:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
        if "url" not in (reader.fieldnames or []):
            raise ValueError("Include a column named url.")
        for row in reader:
            if row["url"] is None or None in row:
                raise ValueError("Malformed target CSV row.")
            url = row["url"].strip()
            if not url:
                continue
            origin = origin_for(url)
            parts = urlsplit(url)
            if parts.path not in {"", "/"} or parts.query or parts.fragment:
                raise ValueError("Use homepage URLs without paths, queries or fragments.")
            targets.add(origin + "/")
    if not targets:
        raise ValueError("The target CSV is empty.")
    db.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS target_list (url TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO target_list VALUES (?)", ((url,) for url in sorted(targets)))
        return conn.total_changes


def import_reviewed_targets(db, contents):
    rows = {}
    for content in contents:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
        if "url" not in (reader.fieldnames or []):
            raise ValueError("Include a column named url.")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("Malformed target CSV row.")
            if not row["url"].strip():
                continue
            url = origin_for(row["url"].strip()) + "/"
            original = urlsplit(row["url"].strip())
            if not public_https(row["url"].strip()) or original.path not in {"", "/"}:
                raise ValueError("Use a public HTTPS homepage without parameters.")
            access = row.get("access", "").strip() or "unresolved"
            policy = row.get("policy_url", "").strip()
            reviewed_on = row.get("reviewed_on", "").strip()
            if access not in {"permitted", "denied", "unresolved"}:
                raise ValueError("Access must be permitted, denied, or unresolved.")
            if (policy and not public_https(policy)) or (access != "unresolved" and not policy):
                raise ValueError("Supply the public HTTPS policy URL for a reviewed decision.")
            if (reviewed_on and date.fromisoformat(reviewed_on) > date.today()) or (
                access != "unresolved" and not reviewed_on
            ):
                raise ValueError("Supply a valid review date.")
            if blocked_history(url):
                access = "denied"
            domain = domain_for(url)
            entry = (url, domain, access, policy, reviewed_on)
            if domain in rows and rows[domain] != entry:
                if rows[domain][0] != url or rows[domain][2] != "unresolved":
                    raise ValueError(f"Conflicting entries for {domain}.")
            rows[domain] = entry
    if not rows:
        raise ValueError("The target CSV is empty.")
    db.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS target_list (url TEXT PRIMARY KEY)")
        conn.execute("""CREATE TABLE IF NOT EXISTS target_reviews (
                     url TEXT PRIMARY KEY, domain TEXT UNIQUE, access TEXT, policy_url TEXT, reviewed_on TEXT)""")
        for url, domain, access, policy, reviewed_on in rows.values():
            conn.execute("INSERT OR IGNORE INTO target_list VALUES (?)", (url,))
            conn.execute("""INSERT INTO target_reviews VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(url) DO UPDATE SET access=excluded.access,
                                policy_url=excluded.policy_url, reviewed_on=excluded.reviewed_on
                            WHERE excluded.access <> 'unresolved'
                               OR target_reviews.access = 'unresolved'""",
                         (url, domain, access, policy, reviewed_on))
    return len(rows)

