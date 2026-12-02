import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from playwright.sync_api import Error

from tracklens.pilot_data import import_reviewed_targets
from tracklens.access import allowed, parse_robots, retry_until
from datetime import datetime, UTC
from tracklens.research import AUDITOR_VERSION, collect, read_research, summarize_research


def admitted(db, *urls):
    rows = ["url,access,policy_url,reviewed_on"]
    rows.extend(f"{url},permitted,{url}policy,2026-01-01" for url in urls)
    return import_reviewed_targets(db, ["\n".join(rows).encode()])


def robots(_url):
    return None, [], 0, None


class ResearchTests(unittest.TestCase):
    def test_interruption_resumes_and_access_denial_skips_remaining_scenarios(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            db = Path(folder) / "research.sqlite3"
            self.assertEqual(admitted(db, "https://blocked.test/", "https://shop.test/"), 2)
            calls = []

            def audit(url, *, evidence_factory, scenarios_to_run, **kwargs):
                scenario, = scenarios_to_run
                calls.append((url, scenario.value))
                if len(calls) == 3:
                    raise KeyboardInterrupt
                session = evidence_factory(scenario)
                blocked = "blocked.test" in url
                session.add("session", url=url, started_at=session.started_at,
                            accessible=not blocked, observed=not blocked,
                            error="access_denied" if blocked else None,
                            outcome="failed" if blocked else "successful" if scenario.value == "no_interaction" else "inconclusive")
                return SimpleNamespace(locale="fr-FR", timezone="Europe/Paris", browser_version="test",
                                       scenarios=[SimpleNamespace(final_origin=url.rstrip("/"))])

            with self.assertRaises(KeyboardInterrupt):
                collect(db, delay=0, auditor=audit, policy_reader=robots)
            targets, rows = read_research(db)
            self.assertEqual([x["status"] for x in summarize_research(targets, rows)], ["failed", "partial"])
            self.assertEqual(collect(db, delay=0, auditor=audit, policy_reader=robots), 1)
            self.assertEqual(collect(db, delay=0, auditor=audit, policy_reader=robots), 0)
            targets, rows = read_research(db)
            self.assertEqual({r["auditor_version"] for r in rows}, {AUDITOR_VERSION})
            self.assertEqual([x["attempted"] for x in summarize_research(targets, rows)], [1, 3])
            self.assertEqual(calls.count(("https://shop.test/", "no_interaction")), 1)
            self.assertEqual([r["error"] for r in rows if r.get("error") == "collection_interrupted"],
                             ["collection_interrupted"])

    def test_browser_worker_failure_does_not_stop_later_scenarios(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            db = Path(folder) / "research.sqlite3"
            admitted(db, "https://shop.test/")

            def audit(url, *, evidence_factory, scenarios_to_run, **kwargs):
                scenario, = scenarios_to_run
                if scenario.value == "reject_all":
                    raise Error("Browser closed")
                session = evidence_factory(scenario)
                session.add("session", url=url, started_at=session.started_at, outcome="inconclusive", observed=True, accessible=True)
                return SimpleNamespace(locale="fr-FR", timezone="Europe/Paris", browser_version="test",
                                       scenarios=[SimpleNamespace(final_origin=url.rstrip("/"))])

            collect(db, delay=0, auditor=audit, policy_reader=robots)
            _, rows = read_research(db)
            self.assertEqual([r["outcome"] for r in rows], ["inconclusive", "failed", "inconclusive"])
            self.assertEqual(rows[1]["error"], "browser_worker_error")

    def test_denial_deferral_and_shared_baseline(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            db = Path(folder) / "research.sqlite3"
            admitted(db, "https://decathlon.fr/", "https://rate.test/", "https://shop.test/")
            import_reviewed_targets(db, [b"url\nhttps://unknown.test/\n"])
            visited = []

            def policy(url):
                if url == "https://rate.test/":
                    return "rate_limited", [], 0, "2030-01-01T00:00:00+00:00"
                self.assertEqual(url, "https://shop.test/")
                return robots(url)

            def audit(url, *, evidence_factory, scenarios_to_run, **kwargs):
                scenario, = scenarios_to_run
                visited.append(scenario.value)
                session = evidence_factory(scenario)
                session.add("session", url=url, started_at=session.started_at, accessible=True,
                            observed=True, outcome="successful")
                return SimpleNamespace(locale="fr-FR", timezone="Europe/Paris", browser_version="test",
                                       scenarios=[SimpleNamespace(final_origin=url.rstrip("/"))])

            collect(db, delay=0, auditor=audit, level="A", policy_reader=policy)
            collect(db, delay=0, auditor=audit, level="B", policy_reader=policy)
            self.assertEqual(visited, ["no_interaction", "reject_all", "accept_all"])
            _, rows = read_research(db)
            self.assertEqual({r["error"] for r in rows if not r["attempted"]},
                             {"historically_blocked", "rate_limited", "policy_review_required"})
            self.assertEqual({r["retry_after"] for r in rows if r.get("error") == "rate_limited"},
                             {"2030-01-01T00:00:00+00:00"})

    def test_robots_and_retry_after(self):
        rules, delay = parse_robots("User-agent: *\nDisallow: /fr/*/cart$\nCrawl-delay: 20\n"
                                   "User-agent: TrackLens\nDisallow: /private\n")
        self.assertEqual(delay, 20)
        self.assertTrue(allowed("/", rules))
        self.assertFalse(allowed("/fr/a/cart", rules))
        self.assertFalse(allowed("/private", rules))
        self.assertEqual(retry_until("90", datetime(2026, 1, 1, tzinfo=UTC)), "2026-01-01T00:01:30+00:00")
