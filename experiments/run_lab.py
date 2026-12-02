"""Run the TrackLens synthetic purchases in sandboxed Chromium."""

import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from tracklens.consent import apply_consent
from tracklens.model import ConsentStatus, Scenario
from tracklens.tracking import RequestRule, classify_request

CAMPAIGN_FIELDS = ("utm_source", "utm_medium", "utm_campaign")
PAID_CAMPAIGNS = {
    ("demo_search", "cpc", "winter_search"): 100,
    ("demo_social", "paid_social", "winter_social"): 50,
}
SPEND = sum(PAID_CAMPAIGNS.values())
TO_EUR = {"EUR": Decimal("1"), "USD": Decimal("0.80")}
ORDERS = {
    order_id: dict(name=name, value_minor=minor, consent=consent,
                   campaign=dict(zip(CAMPAIGN_FIELDS, campaign, strict=True)))
    for order_id, name, minor, consent, campaign in (
        ("LAB-01", "Lampe de bureau", 12000, "granted", ("demo_search", "cpc", "winter_search")),
        ("LAB-02", "Sac de voyage", 8000, "granted", ("demo_social", "paid_social", "winter_social")),
        ("LAB-03", "Fauteuil", 20000, "granted", (None, None, None)),
        ("LAB-04", "Étagère", 10000, "denied", ("demo_search", "cpc", "winter_search")),
        ("LAB-05", "Coussin", 5000, "pending", (None, None, None)),
    )
}
SCENARIOS = {
    "baseline": ("The confirmed receipt triggers one accurately valued purchase after consent.",
                 "Reference replay. The same receipt dispatch remains in place."),
    "duplicate": ("A second confirmation dispatch reports LAB-01 twice under the same transaction ID.",
                  "Remove the second dispatch. Verify one LAB-01 analytics POST and one ledger purchase."),
    "missing": ("A conditional return skips the analytics dispatch for the LAB-02 receipt.",
                "Use the same consent-gated dispatch for LAB-02. Verify the previously absent POST."),
    "value": ("The LAB-01 event divides cents by 1,000 instead of 100.",
              "Use 100 minor units per EUR. Verify LAB-01 carries 120 EUR and the ledger is unchanged."),
    "currency": ("The LAB-01 event labels a EUR amount as USD. The mock report applies the fixture rate.",
                 "Use currency from the checkout receipt. Verify LAB-01 carries EUR and requires no conversion."),
    "attribution": ("The LAB-02 event loses its landing campaign fields and becomes unassigned under the mock rule.",
                    "Carry the landing UTM tuple into LAB-02. Verify paid credit is restored without changing revenue."),
    "consent": ("The analytics guard deliberately admits a saved refusal, allowing the LAB-04 purchase event.",
                "Require a saved grant. Verify a successful LAB-04 checkout with zero analytics POSTs."),
}
BASELINE = (3, 400, 2, 200)
# Expected reported (all count, all EUR, paid count, paid EUR) for the faulty variant.
EXPECTED_BEFORE = {
    "baseline": BASELINE, "duplicate": (4, 520, 3, 320), "missing": (2, 320, 1, 120),
    "value": (3, 292, 2, 92), "currency": (3, 376, 2, 176),
    "attribution": (3, 400, 1, 120), "consent": (4, 500, 3, 300),
}
MOCK_RULE = RequestRule(("127.0.0.1",), re.compile(r"/analytics/collect"),
                        "TrackLens synthetic analytics", "analytics", "measurement")


class LabServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = Lock()
        self.checkouts = {}
        self.reported = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def json_response(self, value):
        self.respond(200, json.dumps(value, ensure_ascii=False).encode())

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path in {"/", "/shop.js"}:
            file, mime = ("shop.html", "text/html") if path.path == "/" else ("shop.js", "text/javascript")
            self.respond(200, (HERE / file).read_bytes(), f"{mime}; charset=utf-8")
        elif path.path == "/product":
            order_id = parse_qs(path.query).get("order_id", [None])[0]
            if order_id not in ORDERS:
                self.respond(404)
                return
            order = ORDERS[order_id]
            self.json_response({key: order[key] for key in ("name", "value_minor")})
        else:
            self.respond(404)

    def do_POST(self):
        if self.path not in {"/checkout", "/analytics/collect"}:
            self.respond(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 2048:
                raise ValueError("Invalid content length")
            event = json.loads(self.rfile.read(length))
            scenario, stage, order_id = (event[key] for key in ("scenario", "stage", "order_id"))
            if scenario not in SCENARIOS or stage not in {"before", "after"}:
                raise ValueError("Unknown experiment")
            order = ORDERS[order_id]
        except (KeyError, ValueError, TypeError):
            self.respond(400)
            return
        key = scenario, stage, order_id
        with self.server.lock:
            if self.path == "/checkout":
                if key in self.server.checkouts:
                    self.respond(409)
                    return
                truth = {
                    "event_name": "checkout_completed", "scenario": scenario, "stage": stage,
                    "transaction_id": order_id, "value_minor": order["value_minor"], "currency": "EUR",
                    "saved_consent": event["consent"], **order["campaign"],
                }
                self.server.checkouts[key] = truth
                self.json_response({field: truth[field] for field in ("transaction_id", "value_minor", "currency")})
            else:
                if key not in self.server.checkouts:
                    self.respond(409)
                    return
                self.server.reported.append(event)
                self.respond(204)


def run_order(browser, origin, scenario, stage, order_id):
    order = ORDERS[order_id]
    choice = order["consent"]
    query = dict(scenario=scenario, stage=stage, order_id=order_id)
    query.update({key: value for key, value in order["campaign"].items() if value is not None})
    wire_events, checkouts, external = [], [], []
    with browser.new_context(locale="fr-FR", timezone_id="Europe/Paris", service_workers="block") as context:
        def restrict(route):
            if route.request.url.startswith(origin + "/"):
                route.continue_()
            else:
                external.append(route.request.url)
                route.abort()

        context.route("**/*", restrict)
        page = context.new_page()
        page.set_default_timeout(5000)

        def observe(response):
            request = response.request
            if request.method != "POST":
                return
            if urlsplit(request.url).path == "/checkout":
                checkouts.append(response.status)
                return
            signal = classify_request(request.url, request.resource_type)
            if signal:
                wire_events.append(dict(status=response.status, signal=signal.signal,
                                        resource_type=signal.resource_type, event=request.post_data_json))

        page.on("response", observe)
        response = page.goto(origin + "/?" + urlencode(query), wait_until="domcontentloaded")
        assert response is not None and response.ok
        click_route = None
        if choice != "pending":
            decision = Scenario.ACCEPT_ALL if choice == "granted" else Scenario.REJECT_ALL
            click_status, click_route = apply_consent(page, decision, 2000, lambda: None, safe_only=True)
            assert click_status == ConsentStatus.CLICKED
        expect(page.locator("#choice-status")).to_have_attribute("data-state", choice)
        saved = page.evaluate("sessionStorage.getItem('tracklens_lab_consent')")
        assert (saved or "pending") == choice
        page.get_by_role("button", name="Simuler la commande").click()
        expect(page.locator("#receipt")).to_have_attribute("data-state", "complete")
    assert checkouts == [200] and not external
    assert all(event["status"] == 204 for event in wire_events)
    return {
        "transaction_id": order_id, "consent_selection": choice, "consent_route": click_route,
        "verified_session_storage_value": saved, "checkout_http_status": checkouts[0],
        "analytics_responses": wire_events,
    }


def expected_events(scenario, stage, truth):
    """Derive exact expected payloads from the order ledger and the scenario specification."""
    events = []
    failure = scenario if stage == "before" else "baseline"
    for order in truth:
        order_id, choice = order["transaction_id"], order["saved_consent"]
        if choice != "granted" and (failure, choice) != ("consent", "denied"):
            continue
        if (failure, order_id) == ("missing", "LAB-02"):
            continue
        event = {
            "scenario": scenario, "stage": stage, "order_id": order_id, "event_name": "purchase",
            "transaction_id": order_id, "value": order["value_minor"] / 100, "currency": "EUR",
            "consent": choice, **{key: order[key] for key in CAMPAIGN_FIELDS},
        }
        changes = {
            ("value", "LAB-01"): {"value": 12},
            ("currency", "LAB-01"): {"currency": "USD"},
            ("attribution", "LAB-02"): dict.fromkeys(CAMPAIGN_FIELDS),
        }
        event.update(changes.get((failure, order_id), {}))
        events.extend([event] * (2 if (failure, order_id) == ("duplicate", "LAB-01") else 1))
    return events


def paid(row):
    return tuple(row[key] for key in CAMPAIGN_FIELDS) in PAID_CAMPAIGNS


def total(rows, value):
    return sum((value(row) for row in rows), Decimal(0))


def event_value(row):
    return Decimal(str(row["value"])) * TO_EUR[row["currency"]]


def order_value(row):
    return Decimal(row["value_minor"]) / 100


def metrics(count, revenue):
    return (Decimal(SPEND) / count if count else None, revenue / SPEND)


def percentage(observed, reference):
    if observed is None or reference is None or not reference:
        return None
    return (observed / reference - 1) * 100


def exported(value):
    return float(round(value, 6)) if isinstance(value, Decimal) else value


def summarize(scenario, stage, truth, events, wires):
    eligible = [row for row in truth if row["saved_consent"] == "granted"]
    paid_truth, paid_eligible, paid_reported = ([row for row in rows if paid(row)] for rows in (truth, eligible, events))
    all_reported = total(events, event_value)
    attributed_revenue = total(paid_reported, event_value)
    actual_paid_revenue = total(paid_truth, order_value)
    expected_paid_revenue = total(paid_eligible, order_value)
    observed_shape = (len(events), all_reported, len(paid_reported), attributed_revenue)
    assert observed_shape == (EXPECTED_BEFORE[scenario] if stage == "before" else BASELINE)
    actual_cpa, actual_roas = metrics(len(paid_truth), actual_paid_revenue)
    expected_cpa, expected_roas = metrics(len(paid_eligible), expected_paid_revenue)
    reported_cpa, reported_roas = metrics(len(paid_reported), attributed_revenue)
    cause, correction = SCENARIOS[scenario]
    values = dict(
        scenario=scenario, stage=stage, paid_spend_eur=SPEND,
        actual_conversions=len(truth), actual_revenue_eur=total(truth, order_value),
        eligible_conversions=len(eligible), eligible_revenue_eur=total(eligible, order_value),
        reported_conversions=len(events), reported_unique_transactions=len({row["transaction_id"] for row in events}),
        reported_revenue_eur=all_reported,
        actual_paid_conversions=len(paid_truth), actual_paid_revenue_eur=actual_paid_revenue,
        eligible_paid_conversions=len(paid_eligible), eligible_paid_revenue_eur=expected_paid_revenue,
        reported_paid_conversions=len(paid_reported), reported_paid_revenue_eur=attributed_revenue,
        actual_paid_cpa_eur=actual_cpa, eligible_paid_cpa_eur=expected_cpa, reported_paid_cpa_eur=reported_cpa,
        actual_paid_roas=actual_roas, eligible_paid_roas=expected_roas, reported_paid_roas=reported_roas,
        cpa_distortion_vs_eligible_pct=percentage(reported_cpa, expected_cpa),
        roas_distortion_vs_eligible_pct=percentage(reported_roas, expected_roas),
        cpa_gap_vs_all_actual_paid_pct=percentage(reported_cpa, actual_cpa),
        roas_gap_vs_all_actual_paid_pct=percentage(reported_roas, actual_roas),
        non_granted_reported_events=sum(row["consent"] != "granted" for row in events),
        ground_truth_event_ids="|".join(row["transaction_id"] for row in truth),
        reported_event_ids="|".join(row["transaction_id"] for row in events),
        browser_measurement_responses=sum(len(order["analytics_responses"]) for order in wires),
        technical_cause=cause, correction=correction, verification="exact_wire_ledger_and_metric_match",
    )
    return {key: exported(value) for key, value in values.items()}


def run(server, origin):
    started = datetime.now(UTC).isoformat()
    experiments = []
    # This fixture-specific rule exists only inside the experiment process.
    with patch("tracklens.tracking.RULES", (MOCK_RULE,)), sync_playwright() as playwright:
        with playwright.chromium.launch(chromium_sandbox=True) as browser:
            chromium_version = browser.version
            for scenario in SCENARIOS:
                for stage in ("before", "after"):
                    browser_evidence = [run_order(browser, origin, scenario, stage, order) for order in ORDERS]
                    truth = [server.checkouts[scenario, stage, order] for order in ORDERS]
                    events = [event for event in server.reported
                              if (event["scenario"], event["stage"]) == (scenario, stage)]
                    observed = [response["event"] for order in browser_evidence for response in order["analytics_responses"]]
                    assert Counter(row["transaction_id"] for row in truth) == Counter(ORDERS.keys())
                    assert [(row["transaction_id"], row["saved_consent"]) for row in truth] == [
                        (key, order["consent"]) for key, order in ORDERS.items()
                    ]
                    assert observed == events == expected_events(scenario, stage, truth)
                    summary = summarize(scenario, stage, truth, events, browser_evidence)
                    experiments.append(dict(summary=summary, ground_truth_events=truth,
                                            reported_events=events, browser_evidence=browser_evidence))
    return {
        "study": "tracklens_controlled_tracking_lab_v1",
        "started_utc": started, "finished_utc": datetime.now(UTC).isoformat(),
        "browser": {"chromium_version": chromium_version, "sandbox_enabled": True, "locale": "fr-FR",
                    "timezone": "Europe/Paris", "context_per_order": True, "traffic_scope": "loopback_only"},
        "model": {
            "currency_rates_to_eur": {code: str(rate) for code, rate in TO_EUR.items()},
            "paid_campaigns": [dict(zip(CAMPAIGN_FIELDS, campaign, strict=True), spend_eur=spend)
                               for campaign, spend in PAID_CAMPAIGNS.items()],
            "attribution": "Exact match on all three campaign fields. Other hits receive no paid credit.",
            "counting": "One conversion per accepted analytics POST. No deduplication or modelling.",
            "consent": "Only an explicit grant is eligible for optional measurement. Pending is denied by default.",
        },
        "experiments": experiments,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="Open a loopback-only server for manual demo use.")
    args = parser.parse_args()
    with LabServer() as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        if args.serve:
            print(f"{origin}/?scenario=baseline&stage=after&order_id=LAB-01", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                return
            return
        listener = Thread(target=server.serve_forever, daemon=True)
        listener.start()
        try:
            result = run(server, origin)
        finally:
            server.shutdown()
            listener.join()
    output = ROOT / "data" / "experiments"
    output.mkdir(parents=True, exist_ok=True)
    rows = [experiment["summary"] for experiment in result["experiments"]]
    with (output / "experiment_results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / "experiment_results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(rows)} runs, {sum(row['actual_conversions'] for row in rows)} simulated orders, "
          f"{sum(row['reported_conversions'] for row in rows)} captured analytics responses.")


if __name__ == "__main__":
    main()
