"""Versioned research queue with a checkpoint after each isolated session."""

import argparse
import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from .access import ACCESS_ERRORS, blocked_history, domain_for, read_robots
from .audit import audit_page, origin_for
from .evidence import PILOT_DIR, PilotSession, now
from .model import Scenario
from .pilot_data import FIELDS, export_csv, import_reviewed_targets
from .research_evidence import ResearchSession

AUDITOR_VERSION = "4.0.0"
RESEARCH_DB = PILOT_DIR.parent / "research" / "tracklens.sqlite3"
VALIDATION_DB = PILOT_DIR.parent / "validation" / "tracklens.sqlite3"
RESEARCH_FIELDS = [*FIELDS, "auditor_version", "attempted", "browser_origin", "accessible", "observed",
                   "access_status", "evidence_quality", "retry_after", "research_level", "policy_url", "reviewed_on",
                   "consent_signal_class"]
TIMINGS = dict(observation_ms=5000, consent_timeout_ms=4500, navigation_timeout_ms=35000)
SCHEMA = """
CREATE TABLE IF NOT EXISTS target_list (url TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS research_sessions (
    url TEXT NOT NULL REFERENCES target_list(url),
    version TEXT NOT NULL,
    scenario TEXT NOT NULL,
    records TEXT NOT NULL,
    PRIMARY KEY (url, version, scenario)
);
CREATE TABLE IF NOT EXISTS research_active (
    url TEXT NOT NULL, version TEXT NOT NULL, scenario TEXT NOT NULL,
    session_id TEXT NOT NULL, started_at TEXT NOT NULL,
    PRIMARY KEY (url, version, scenario)
);
CREATE TABLE IF NOT EXISTS target_reviews (
    url TEXT PRIMARY KEY, domain TEXT UNIQUE, access TEXT, policy_url TEXT, reviewed_on TEXT
);
CREATE TABLE IF NOT EXISTS domain_stops (
    domain TEXT PRIMARY KEY, reason TEXT NOT NULL, retry_after TEXT
);
"""


@contextmanager
def collection_lock(database):
    # A separate SQLite file coordinates collectors without locking imports or result writes.
    with closing(sqlite3.connect(database.with_suffix(".runner.sqlite3"), timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("The collection lock is unavailable. Check for another collector.") from exc
        yield


def audit_session(session, auditor=audit_page):
    result = auditor(session.home, evidence_factory=lambda _: session,
                     scenarios_to_run=(session.scenario,), **TIMINGS)
    summary = next(r for r in session.rows if r["record_type"] == "session")
    for row in session.rows:
        row.update(locale=result.locale, timezone=result.timezone,
                   browser_version=result.browser_version, **TIMINGS)
    if result.scenarios[0].final_origin:
        summary["browser_origin"] = result.scenarios[0].final_origin


def fail_session(session, error):
    session.rows[:] = [row for row in session.rows if row["record_type"] != "session"]
    relative = Path("screenshots") / session.base["session_id"]
    existing = {row["screenshot"] for row in session.rows if "screenshot" in row}
    for photo in (session.folder / relative).glob("homepage-*.png"):
        reference = (relative / photo.name).as_posix()
        if reference not in existing:
            session.add("screenshot", checkpoint=photo.stem.removeprefix("homepage-"), screenshot=reference)
    session.add("session", url=session.home, started_at=session.started_at, outcome="failed",
                error=error, consent_status="not_attempted", verification="not_attempted")


def run_worker(session):
    with tempfile.TemporaryDirectory(dir=session.folder, prefix="worker-", ignore_cleanup_errors=True) as directory:
        job = Path(directory) / "job.json"
        result = job.with_name("result.json")
        job.write_text(json.dumps({
            "url": session.home, "scenario": session.scenario.value, "folder": str(session.folder.resolve()),
            "session_id": session.base["session_id"], "started_at": session.started_at,
            "strict": getattr(session, "strict_access", False), "rules": getattr(session, "rules", ()),
        }), encoding="utf-8")
        with subprocess.Popen([sys.executable, "-m", "tracklens.research_worker", str(job.resolve())],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as worker:
            try:
                status = worker.wait(timeout=120)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                if sys.platform == "win32":
                    try:
                        subprocess.run(["taskkill.exe", "/pid", str(worker.pid), "/t", "/f"],
                                       capture_output=True, timeout=10, check=False)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if worker.poll() is None:
                    worker.kill()
                worker.wait(timeout=10)
                if isinstance(exc, KeyboardInterrupt):
                    raise
                fail_session(session, "browser_worker_timeout")
                return
        if status != 0 or not result.is_file():
            fail_session(session, "browser_worker_exit")
            return
        session.rows = json.loads(result.read_text(encoding="utf-8"))


def save_session(conn, session, version, *, attempted, review=None):
    summary = next(r for r in session.rows if r["record_type"] == "session")
    if review is not None:
        error = summary.get("error")
        if error == "rate_limited":
            access_status = "deferred"
        elif error in ACCESS_ERRORS or error == "historically_blocked":
            access_status = "access_denied"
        elif error in {"policy_denied", "robots_disallowed"}:
            access_status = "policy_excluded"
        elif not attempted:
            access_status = "withheld"
        elif summary.get("accessible"):
            access_status = "accessible"
        else:
            access_status = "technical_failure"
        summary.update(access_status=access_status, accessible=summary.get("accessible", False),
                       observed=summary.get("observed", False),
                       evidence_quality=summary.get("evidence_quality", "unavailable"))
        for row in session.rows:
            row["research_level"] = "A" if session.scenario == Scenario.NO_INTERACTION else "B"
            for key, value in zip(("policy_url", "reviewed_on"), review):
                if value:
                    row[key] = value
    for row in session.rows:
        row.update(auditor_version=version, attempted=attempted)
    with conn:
        conn.execute("INSERT INTO research_sessions VALUES (?,?,?,?)", (
            session.home, version, session.scenario.value, json.dumps(session.rows, ensure_ascii=False),
        ))
        conn.execute("DELETE FROM research_active WHERE url=? AND version=? AND scenario=?",
                     (session.home, version, session.scenario.value))
        if review is not None and summary.get("error") in ACCESS_ERRORS | {"robots_disallowed"}:
            conn.execute("INSERT OR IGNORE INTO domain_stops VALUES (?,?,?)",
                         (domain_for(session.home), summary["error"], summary.get("retry_after")))


def collect(database, *, limit=None, delay=15, auditor=None, level="B", policy_reader=read_robots,
            selected_urls=None):
    if level not in {"A", "B"}:
        raise ValueError("Level must be A or B.")
    planned = (Scenario.NO_INTERACTION,) if level == "A" else tuple(Scenario)
    database.parent.mkdir(parents=True, exist_ok=True)
    with collection_lock(database), closing(sqlite3.connect(database)) as conn:
        conn.executescript(SCHEMA)
        for url, version, scenario, session_id, started_at in conn.execute(
            "SELECT url, version, scenario, session_id, started_at FROM research_active"
        ).fetchall():
            interrupted = PilotSession(urlsplit(url).hostname, Scenario(scenario), url, None, folder=database.parent)
            interrupted.base["session_id"] = session_id
            interrupted.started_at = started_at
            fail_session(interrupted, "collection_interrupted")
            review = conn.execute("SELECT policy_url, reviewed_on FROM target_reviews WHERE url=?", (url,)).fetchone()
            save_session(conn, interrupted, version, attempted=True, review=review or ("", ""))
        targets = conn.execute("""SELECT t.url, r.access, r.policy_url, r.reviewed_on FROM target_list t
                                LEFT JOIN target_reviews r ON r.url = t.url ORDER BY t.url""").fetchall()
        if selected_urls is not None:
            if not selected_urls <= {target[0] for target in targets}:
                raise ValueError("The selection contains a URL that has not been staged.")
            targets = [target for target in targets if target[0] in selected_urls]
        processed = 0
        ran_browser = False
        for url, access, policy, reviewed_on in targets:
            completed = {
                scenario: next(r for r in json.loads(payload) if r["record_type"] == "session")
                for scenario, payload in conn.execute(
                    "SELECT scenario, records FROM research_sessions WHERE url=? AND version=?",
                    (url, AUDITOR_VERSION),
                )
            }
            reopen_review = access in {"permitted", "denied"}
            if all(s.value in completed and (not reopen_review or
                   completed[s.value].get("error") != "policy_review_required") for s in planned):
                continue
            if limit is not None and processed >= limit:
                break
            processed += 1
            review = (policy, reviewed_on)
            stop = conn.execute("SELECT reason, retry_after FROM domain_stops WHERE domain=?",
                                (domain_for(url),)).fetchone()
            retry, rules, site_delay = None, [], 0
            if blocked_history(url):
                access_error = "historically_blocked"
            elif stop:
                access_error, retry = stop
            elif access == "denied":
                access_error = "policy_denied"
            elif access != "permitted" or not all(review):
                access_error = "policy_review_required"
            elif Scenario.NO_INTERACTION.value in completed and not completed[Scenario.NO_INTERACTION.value].get(
                "observed"
            ) and completed[Scenario.NO_INTERACTION.value].get("error") != "policy_review_required":
                access_error = "baseline_unavailable"
            else:
                if ran_browser and delay:
                    sleep(delay)
                ran_browser = True
                access_error, rules, site_delay, retry = policy_reader(url)
                if not access_error and max(delay, site_delay):
                    sleep(max(delay, site_delay))
            for scenario in planned:
                if scenario.value in completed and completed[scenario.value].get("error") == "policy_review_required":
                    if access_error == "policy_review_required":
                        continue
                    with conn:
                        conn.execute("DELETE FROM research_sessions WHERE url=? AND version=? AND scenario=?",
                                     (url, AUDITOR_VERSION, scenario.value))
                    del completed[scenario.value]
                if scenario.value in completed:
                    continue
                session = ResearchSession(urlsplit(url).hostname, scenario, url, None,
                                          folder=database.parent, rules=rules)
                attempted = not bool(access_error)
                if access_error:
                    session.add("session", url=url, started_at=session.started_at, outcome="not_attempted",
                                error=access_error, consent_status="not_attempted", verification="not_attempted",
                                retry_after=retry)
                else:
                    with conn:
                        conn.execute("INSERT INTO research_active VALUES (?,?,?,?,?)", (
                            url, AUDITOR_VERSION, scenario.value, session.base["session_id"], session.started_at,
                        ))
                    try:
                        if auditor is None:
                            run_worker(session)
                        else:
                            audit_session(session, auditor)
                    except (ValueError, RuntimeError, PlaywrightError) as exc:
                        fail_session(session, "browser_worker_error" if isinstance(exc, PlaywrightError)
                                     else f"scenario_{type(exc).__name__}")
                    summary = next(r for r in session.rows if r["record_type"] == "session")
                    access_error = summary["error"] if summary.get("error") in ACCESS_ERRORS else None
                    retry = summary.get("retry_after")
                    if scenario == Scenario.NO_INTERACTION and not summary.get("observed") and not access_error:
                        access_error = "baseline_unavailable"
                save_session(conn, session, AUDITOR_VERSION, attempted=attempted, review=review)
                if attempted and scenario != planned[-1] and not access_error and max(delay, site_delay):
                    sleep(max(delay, site_delay))
                print(f"{url} {scenario.value} {session.rows[-1]['outcome']}", flush=True)
        return processed


def read_research(database, version=AUDITOR_VERSION):
    if not database.is_file():
        return [], []
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        targets = [r[0] for r in conn.execute("SELECT url FROM target_list ORDER BY url")] if "target_list" in tables else []
        records = [r for (body,) in conn.execute(
            "SELECT records FROM research_sessions WHERE version=? ORDER BY rowid", (version,),
        ) for r in json.loads(body)] if "research_sessions" in tables else []
    return targets, records


def summarize_research(targets, records, level="B"):
    by_url = defaultdict(list)
    for row in records:
        if row["record_type"] == "session":
            by_url[row["url"]].append(row)
    summaries = []
    for url in targets:
        sessions = by_url[url]
        outcomes = {r["outcome"] for r in sessions}
        baseline = next((r for r in sessions if r["scenario"] == Scenario.NO_INTERACTION), {})
        expected = 1 if level == "A" else len(Scenario)
        if baseline.get("access_status") in {"deferred", "access_denied", "policy_excluded", "withheld"}:
            status = "failed" if baseline["access_status"] == "access_denied" else baseline["access_status"]
        elif outcomes == {"failed", "not_attempted"}:
            status = "failed"
        elif len(sessions) < expected:
            status = "pending" if not sessions else "partial"
        elif len(outcomes) == 1:
            status = next(iter(outcomes))
        elif outcomes == {"failed", "inconclusive"}:
            status = "inconclusive"
        else:
            status = "partial"
        verified = sum(r.get("verification") == "saved_choice_verified" for r in sessions)
        complete_comparison = (expected == 3 and baseline.get("observed") and verified == 2
                               and all(r["outcome"] == "successful" for r in sessions))
        summaries.append(dict(url=url, status=status, access=baseline.get("access_status", "unrecorded"),
                              observed=bool(baseline.get("observed")), completed=len(sessions),
                              attempted=sum(r["attempted"] for r in sessions),
                              verified_choices=verified, complete_comparison=bool(complete_comparison),
                              errors=", ".join(sorted({r["error"] for r in sessions if r.get("error")}))))
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=RESEARCH_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("import")
    add.add_argument("files", nargs="+", type=Path)
    run = commands.add_parser("run")
    run.add_argument("--limit", type=int, required=True, help="Maximum number of pending websites to process.")
    run.add_argument("--level", choices=("A", "B"), required=True)
    run.add_argument("--targets", type=Path, help="Optional CSV selecting staged homepages.")
    export = commands.add_parser("export")
    export.add_argument("stem", type=Path)
    args = parser.parse_args()
    if args.db.resolve().parent.name != "research":
        parser.error("Use a research database in a research directory.")
    if args.command == "import":
        count = import_reviewed_targets(args.db, [p.read_bytes() for p in args.files])
        print(f"Staged or updated {count} targets.")
    elif args.command == "export":
        _, records = read_research(args.db)
        args.stem.with_suffix(".csv").write_bytes(export_csv(records, RESEARCH_FIELDS))
        args.stem.with_suffix(".json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    elif args.limit < 1:
        parser.error("--limit must be positive.")
    else:
        selected = None
        if args.targets:
            with args.targets.open(encoding="utf-8-sig", newline="") as stream:
                rows = csv.DictReader(stream)
                if "url" not in (rows.fieldnames or []):
                    parser.error("The selection CSV requires a url column.")
                selected = {origin_for(row["url"].strip()) + "/" for row in rows if row.get("url")}
                if not selected:
                    parser.error("The selection CSV is empty.")
        processed = collect(args.db, limit=args.limit, level=args.level, selected_urls=selected)
        print(f"Processed {processed} websites using {AUDITOR_VERSION}.")


if __name__ == "__main__":
    main()
