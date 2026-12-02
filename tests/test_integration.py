import os
import re
import tempfile
import unittest
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from streamlit.testing.v1 import AppTest

from tracklens.__main__ import main
from tracklens.audit import audit_page
from tracklens.evidence import PilotSession
from tracklens.research import run_worker
from tracklens.research_evidence import ResearchSession
from tracklens.pilot_data import load_records, import_csvs, export_csv
from tracklens.model import ConsentStatus, Phase, Scenario
from tracklens.storage import read_dataset, save_audit
from tracklens.tracking import RequestRule


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures")
FIXTURE_RULES = (
    RequestRule(("127.0.0.1",), re.compile(r"/signals/loader"), "Synthetic", "tag_manager", "loader"),
    RequestRule(("127.0.0.1",), re.compile(r"/signals/collect/[^/]+"), "Synthetic", "analytics", "measurement"),
)


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/direct/FIXTURE_PRIVATE_LANDING?ref=FIXTURE_PRIVATE_URL")
            self.end_headers()
            return
        if path.startswith("/signals/"):
            self.send_response(204)
            self.end_headers()
            return
        if path == "/blocked":
            self.send_error(403)
            return
        fixtures = {
            "/": "direct.html",
            "/direct": "direct.html",
            "/direct/FIXTURE_PRIVATE_LANDING": "direct.html",
            "/preferences": "preferences.html",
            "/consent-frame": "consent-frame.html",
            "/no-banner": "no-banner.html",
            "/product": "product.html",
            "/global-preferences": "global-preferences.html",
        }
        fixture = fixtures.get(path)
        if fixture is None:
            self.send_error(404)
            return
        body = (FIXTURES / fixture).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.do_GET()

    def log_message(self, *_):
        pass


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.addClassCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(server.shutdown)
        cls.origin = f"http://127.0.0.1:{server.server_port}"
        cls.run_audit = staticmethod(partial(audit_page, observation_ms=200, consent_timeout_ms=750))
        cls.enterClassContext(patch("tracklens.tracking.RULES", FIXTURE_RULES))

    def test_direct_consent_phases_and_context_isolation(self):
        audit = self.run_audit(self.origin + "/redirect?ref=FIXTURE_PRIVATE_INPUT")
        baseline, reject, accept = audit.scenarios
        self.assertEqual([row.scenario for row in audit.scenarios], list(Scenario))
        self.assertEqual(
            [row.consent_status for row in audit.scenarios],
            [ConsentStatus.NOT_ATTEMPTED, ConsentStatus.CLICKED, ConsentStatus.CLICKED],
        )
        self.assertEqual([row.consent_route for row in audit.scenarios], [None, "direct", "direct"])
        for row in audit.scenarios:
            self.assertIsNone(row.error)
            self.assertEqual(row.final_origin, self.origin)
            self.assertEqual(
                [(phase, signal.signal, count) for (phase, signal), count in row.requests.items()],
                [(Phase.BEFORE_ACTION, "loader", 1)]
                + ([(Phase.AFTER_ACTION_ATTEMPT, "measurement", 1)] if row is accept else []),
            )
            pre = {cookie.name: count for (phase, cookie), count in row.cookies.items()
                   if phase == Phase.BEFORE_ACTION}
            self.assertEqual(pre, {"(unclassified)": 2})

        def after_cookie_names(row):
            return {cookie.name for phase, cookie in row.cookies if phase == Phase.AFTER_ACTION_ATTEMPT}

        self.assertEqual(after_cookie_names(baseline), set())
        self.assertEqual(after_cookie_names(reject), {"(unclassified)", "OptanonConsent"})
        self.assertEqual(after_cookie_names(accept), {"(unclassified)", "OptanonConsent", "_ga_*"})

        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            db = Path(directory) / "tracklens.sqlite3"
            self.assertEqual(save_audit(db, audit), 1)
            self.assertEqual(save_audit(db, audit), 2)
            self.assertEqual(read_dataset(db, "scenarios")["audit_id"].tolist(), [2, 2, 2, 1, 1, 1])
            self.assertEqual(len(read_dataset(db, "requests", 1)), 4)
            self.assertIn("_ga_*", read_dataset(db, "cookies", 1)["name"].tolist())
            self.assertNotIn(b"FIXTURE_PRIVATE", db.read_bytes())
            self.assertNotIn(b"MEASUREMENT123", db.read_bytes())

    def test_preferences_inside_an_iframe(self):
        audit = self.run_audit(self.origin + "/preferences")
        _, reject, accept = audit.scenarios
        self.assertEqual((reject.consent_status, reject.consent_route), (ConsentStatus.CLICKED, "preferences"))
        self.assertEqual((accept.consent_status, accept.consent_route), (ConsentStatus.CLICKED, "direct"))
        self.assertIn("OptanonConsent", {cookie.name for _, cookie in reject.cookies})
        self.assertIn("_fbp", {cookie.name for _, cookie in accept.cookies})

    def test_missing_banner_stays_unavailable_and_ignores_decoy(self):
        audit = self.run_audit(self.origin + "/no-banner")
        self.assertEqual(
            [row.consent_status for row in audit.scenarios],
            [ConsentStatus.NOT_ATTEMPTED, ConsentStatus.UNAVAILABLE, ConsentStatus.UNAVAILABLE],
        )
        self.assertFalse(any(row.requests or row.error for row in audit.scenarios))

    def test_global_preferences_are_saved_without_clicking_a_purpose(self):
        baseline, reject, accept = self.run_audit(self.origin + "/global-preferences").scenarios
        self.assertFalse(baseline.cookies)
        for choice in (reject, accept):
            self.assertEqual(choice.consent_status, ConsentStatus.CLICKED)
            self.assertIn("didomi_token", {cookie.name for _, cookie in choice.cookies})

    def test_real_worker_saves_a_single_loopback_session(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            session = PilotSession("Fixture", Scenario.NO_INTERACTION, self.origin + "/direct",
                                   None, folder=Path(folder))
            run_worker(session)
            self.assertEqual(session.rows[-1]["outcome"], "successful")
            self.assertTrue(any("screenshot" in record for record in session.rows))

            strict = ResearchSession("Fixture", Scenario.NO_INTERACTION, self.origin + "/", None,
                                     folder=Path(folder))
            run_worker(strict)
            self.assertTrue(strict.rows[-1].get("observed"), strict.rows)
            self.assertFalse(any("screenshot" in record for record in strict.rows))

    def test_strict_worker_blocks_redirect_before_request(self):
        hits = []

        class RedirectHandler(FixtureHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/account")
                self.end_headers()

        with ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/"
                with tempfile.TemporaryDirectory(dir=ROOT) as folder:
                    session = ResearchSession("Fixture", Scenario.NO_INTERACTION, url, None, folder=Path(folder))
                    run_worker(session)
                self.assertEqual(hits, ["/"])
                self.assertEqual(session.rows[-1].get("error"), "navigation_outside_reviewed_scope")
            finally:
                server.shutdown()
                worker.join()

    def test_disabled_choice_is_distinguished_from_an_unavailable_choice(self):
        audit = self.run_audit(self.origin + "/preferences?disabled=1")
        _, reject, accept = audit.scenarios
        self.assertEqual(reject.consent_status, ConsentStatus.CLICKED)
        self.assertEqual((accept.consent_status, accept.consent_route), (ConsentStatus.ACTION_FAILED, "direct"))
        self.assertNotIn("_fbp", {cookie.name for _, cookie in accept.cookies})

    def test_http_access_denial_is_recorded(self):
        audit = self.run_audit(self.origin + "/blocked")
        for row in audit.scenarios:
            self.assertEqual((row.http_status, row.error), (403, "http_error"))
            self.assertEqual(row.consent_status, ConsentStatus.NOT_ATTEMPTED)

    def test_cli_and_dashboard(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            db = Path(directory) / "tracklens.sqlite3"
            csv = Path(directory) / "requests.csv"
            self.assertEqual(main(["audit", self.origin + "/direct", "--db", str(db),
                                   "--observation-ms", "200", "--consent-timeout-ms", "750"]), 0)
            self.assertEqual(main(["export", "requests", str(csv), "--db", str(db), "--audit-id", "1"]), 0)
            report = csv.read_text(encoding="utf-8-sig")
            self.assertIn("accept_all,after_action_attempt,Synthetic,analytics,measurement", report)
            self.assertNotIn("FIXTURE_PRIVATE", report)

            with patch.dict(os.environ, {"TRACKLENS_DB": str(db)}):
                dashboard = AppTest.from_file(str(ROOT / "dashboard.py")).run()
            self.assertFalse(dashboard.exception)
            self.assertEqual([section.value for section in dashboard.subheader],
                             ["Consent scenarios", "Tracking requests", "Cookie snapshots"])
            self.assertEqual(len(dashboard.dataframe[0].value), 3)

    def test_pilot_product_context_privacy_and_round_trip(self):
        sessions = []
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            def start(scenario):
                session = PilotSession("Fixture", scenario, self.origin, self.origin + "/product", folder=folder)
                sessions.append(session)
                return session
            audit = self.run_audit(self.origin + "/global-preferences", evidence_factory=start)
            rows = [r for s in sessions for r in s.rows]
            summaries = [r for r in rows if r["record_type"] == "session"]
            self.assertEqual([r["product_outcome"] for r in summaries], ["loaded"] * 3)
            self.assertEqual([r["verification"] for r in summaries], ["not_attempted", "saved_choice_verified", "saved_choice_verified"])
            product = [r for r in rows if r["page"] == "product"]
            self.assertEqual(sum(r.get("event") == "view_item" for r in product), 3)
            self.assertEqual(sum(r.get("consent_state") == "denied" for r in product), 3)
            self.assertEqual([r["scenario"] for r in product if r.get("name") == "_ga_*"], ["accept_all"])
            self.assertTrue(all((folder / r["screenshot"]).is_file() for r in rows if "screenshot" in r))
            csv = export_csv(rows)
            self.assertNotIn(b"FIXTURE_PRIVATE", csv)
            db = folder / "imported.sqlite3"
            self.assertEqual(import_csvs(db, [csv, csv]), 3)
            self.assertEqual(import_csvs(db, [csv]), 0)
            self.assertEqual(load_records(db), rows)
            self.assertEqual(len(audit.scenarios), 3)

            sessions.clear()
            self.run_audit(self.origin + "/global-preferences?mismatch", evidence_factory=start,
                           scenarios_to_run=(Scenario.REJECT_ALL,))
            mismatched = next(r for r in sessions[0].rows if r["record_type"] == "session")
            self.assertEqual((mismatched["verification"], mismatched["outcome"], mismatched["product_outcome"]),
                             ("saved_choice_mismatch", "failed", "skipped_unverified_choice"))
