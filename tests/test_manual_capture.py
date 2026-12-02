import csv
import io
import json
import unittest

from experiments.import_manual_capture import TEMPLATE, convert, load_capture, origin, timestamp


def entry(url, *, when="2026-12-01T10:00:00.000Z", body="", status=204):
    return {
        "startedDateTime": when,
        "request": {
            "url": url, "method": "POST", "headers": [{"name": "Authorization", "value": "TL_PRIVATE_AUTH"}],
            "cookies": [{"name": "test", "value": "TL_PRIVATE_COOKIE"}],
            "postData": {"text": body},
        },
        "response": {"status": status, "content": {"text": "TL_PRIVATE_RESPONSE"}},
        "_initiator": {"url": "https://example.test/TL_PRIVATE_INITIATOR"},
    }


class ManualCaptureTests(unittest.TestCase):
    def test_only_allowlisted_values_can_reach_csv(self):
        source = [
            entry("https://www.example.test/TL_PRIVATE_PATH?email=TL_PRIVATE_EMAIL"),
            entry("https://googletagmanager.com/gtm.js?id=TL_PRIVATE_CONTAINER"),
            entry(
                "https://TL_PRIVATE_SUBDOMAIN.google-analytics.com/g/collect?"
                "en=view_item&cid=TL_PRIVATE_CLIENT&gcs=G100&gcd=TL_PRIVATE_SIGNAL#TL_PRIVATE_FRAGMENT",
                when="2026-12-01T10:00:10.000Z", body="uid=TL_PRIVATE_USER",
            ),
            entry("https://www.google.com/pagead/conversion/TL_PRIVATE_ID", status=503),
            entry("https://www.google.com.evil.test/pagead/conversion/NOT_A_MATCH"),
        ]
        _, rows = convert(source, "https://www.example.test", "reject_optional",
                          choice_time=timestamp("2026-12-01T11:00:05+01:00"))
        with TEMPLATE.open(encoding="utf-8-sig", newline="") as stream:
            fields = next(csv.reader(stream))
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        self.assertNotIn("TL_PRIVATE", buffer.getvalue())
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["consent_verification"], "inconclusive")
        self.assertEqual(rows[1]["signal_type"], "loader")
        self.assertEqual(rows[1]["phase"], "before_choice")
        self.assertEqual(rows[2]["phase"], "after_choice")
        self.assertEqual(rows[2]["event_name"], "view_item")
        self.assertEqual(rows[2]["consent_signal_summary"], "gcs=G100 gcd_present")
        self.assertEqual(rows[2]["endpoint_host"], "google-analytics.com")
        self.assertEqual(rows[3]["request_status"], 503)
        self.assertEqual(rows[3]["endpoint_path_sanitized"], "")

    def test_demo_requires_opt_in_and_matching_port(self):
        # This payload shape matches the captured local lab without requiring its saved outputs.
        body = json.dumps({"event_name": "purchase", "transaction_id": "LAB-01"})
        site = "http://127.0.0.1:8123"
        entries = [
            entry(site + "/checkout", body=body),
            entry(site + "/analytics/collect", body=body),
            entry("http://127.0.0.1:8124/analytics/collect", body=body),
        ]
        self.assertEqual(len(convert(entries, site, "accept_optional")[1]), 1)
        _, rows = convert(entries, site, "accept_optional", demo=True)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["event_name"], "purchase")
        self.assertNotIn("LAB-01", str(rows))
        self.assertEqual(rows[1]["phase"], "")

    def test_empty_capture_and_bad_inputs(self):
        self.assertEqual(load_capture('{"log":{"entries":[]}}'), [])
        self.assertEqual(origin("https://WWW.Example.fr:443/"), "https://www.example.fr")
        with self.assertRaisesRegex(ValueError, "DevTools"):
            load_capture("TL_PRIVATE_INPUT")
        with self.assertRaises(ValueError):
            origin("https://www.example.fr/account?identifier=TL_PRIVATE_ID")


if __name__ == "__main__":
    unittest.main()
