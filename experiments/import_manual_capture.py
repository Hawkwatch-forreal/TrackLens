"""Convert Chrome DevTools HAR in memory to TrackLens manual evidence."""

import argparse
import csv
import ctypes
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracklens.tracking import RULES

TEMPLATE = ROOT / "data" / "experiments" / "manual_audit_template.csv"
MAX_INPUT = 32 * 1024 * 1024
SCENARIOS = ("no_interaction", "reject_optional", "accept_optional")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
SAFE_METHODS = {"GET", "POST", "HEAD", "OPTIONS"}
GA_EVENTS = {name: name for name in (
    "page_view", "view_item", "view_item_list", "select_item", "add_to_cart",
    "view_cart", "begin_checkout", "purchase", "add_to_wishlist", "search",
    "view_promotion", "select_promotion", "generate_lead", "session_start",
    "first_visit", "user_engagement", "scroll",
)}
PIXEL_EVENTS = {name: name for name in (
    "PageView", "ViewContent", "Search", "AddToCart", "InitiateCheckout", "Purchase",
    "CompletePayment", "Lead", "ViewItem",
)}
GCS = {code: f"gcs={code}" for code in ("G100", "G101", "G110", "G111")}
STATIC_PATHS = {
    "/gtm.js", "/ns.html", "/gtag/js", "/collect", "/g/collect", "/j/collect",
    "/r/collect", "/mp/collect", "/analytics.js", "/ga.js", "/tr",
    "/bat.js", "/px/collect", "/tag", "/activity", "/activityi",
    "/i18n/pixel/events.js", "/pixel/track", "/pixel/batch",
    "/i18n/pixel/track", "/i18n/pixel/batch",
}


def windows_clipboard(consume):
    """Read Unicode clipboard text, then clear the validated capture after saving."""
    if sys.platform != "win32":
        raise ValueError("Clipboard mode requires Windows. Use --stdin for offline test inputs.")
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.argtypes = (ctypes.c_uint,)
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalSize.argtypes = (ctypes.c_void_p,)
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
    if not user32.OpenClipboard(None):
        raise ValueError("Windows clipboard is busy. Retry the command.")
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        size = kernel32.GlobalSize(handle) if handle else 0
        if not size or size > MAX_INPUT * 2:
            raise ValueError("Clipboard needs a DevTools HAR capture under 32 MiB.")
        address = kernel32.GlobalLock(handle)
        if not address:
            raise ValueError("Windows clipboard could not be read.")
        try:
            capture = ctypes.wstring_at(address, size // ctypes.sizeof(ctypes.c_wchar)).split("\0", 1)[0]
        finally:
            kernel32.GlobalUnlock(handle)
        result = consume(capture)
        if not user32.EmptyClipboard():
            print("CSV saved. Clear the current Windows clipboard manually.", file=sys.stderr)
        return result
    finally:
        user32.CloseClipboard()


def origin(value):
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:
        raise ValueError("Provide the approved site origin, such as https://www.example.fr.") from None
    if (url.scheme not in {"https", "http"} or not host or not HOST.fullmatch(host)
            or url.username is not None or url.path not in {"", "/"} or url.query or url.fragment):
        raise ValueError("Provide only the site origin, without credentials, path, query or fragment.")
    suffix = f":{port}" if port and port != {"http": 80, "https": 443}[url.scheme] else ""
    return f"{url.scheme}://{host}{suffix}"


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def params(value):
    try:
        return parse_qs(value, max_num_fields=512) if len(value) <= 262144 else {}
    except ValueError:
        return {}


def recognized_fields(request, url, vendor):
    """Return fixed values only. Request parameters themselves never leave memory."""
    query = params(url.query)
    post = request.get("postData")
    post = post if isinstance(post, dict) else {}
    text = post.get("text")
    if not isinstance(text, str) or len(text) > 262144:
        text = ""
    if vendor == "TrackLens demo":
        try:
            event = json.loads(text)
        except (ValueError, RecursionError):
            return "", ""
        return ("purchase" if isinstance(event, dict) and event.get("event_name") == "purchase" else ""), ""
    if vendor in {"Google Analytics", "Google Ads", "Google Floodlight"}:
        form = params(text)
        # Ambiguous or repeated values are left blank.
        names = query.get("en", []) + form.get("en", [])
        codes = query.get("gcs", []) + form.get("gcs", [])
        name = GA_EVENTS.get(names[0], "") if vendor == "Google Analytics" and len(names) == 1 else ""
        consent = GCS.get(codes[0], "") if len(codes) == 1 else ""
        if "gcd" in query or "gcd" in form:
            consent = f"{consent} gcd_present".strip()
        return name, consent
    if vendor == "Meta Pixel":
        names = query.get("ev", [])
        return (PIXEL_EVENTS.get(names[0], "") if len(names) == 1 else ""), ""
    return "", ""


def recognized_request(url, site, demo):
    host = url.hostname
    if url.scheme not in {"https", "http"} or not host or url.username is not None:
        return None
    if demo and url.netloc == urlsplit(site).netloc and url.path == "/analytics/collect":
        return "TrackLens demo", "measurement", "127.0.0.1", "/analytics/collect"
    for rule in RULES:
        domain = next((domain for domain in rule.domains if host == domain or host.endswith("." + domain)), None)
        if domain and rule.path.fullmatch(url.path):
            path = url.path.rstrip("/")
            # Dynamic paths may contain account or site IDs. Keep only fixed paths.
            return rule.vendor, rule.signal, domain, path if path in STATIC_PATHS else ""
    return None


def load_capture(raw):
    if len(raw) > MAX_INPUT:
        raise ValueError("Capture exceeds 32 MiB. Use a smaller DevTools observation.")
    try:
        entries = json.loads(raw.lstrip("\ufeff"))["log"]["entries"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Expected Chrome DevTools Copy all as HAR (sanitized).") from None
    if not isinstance(entries, list):
        raise ValueError("Expected a HAR log with a list of entries.")
    return entries


def convert(entries, site, scenario, *, choice_time=None, demo=False):
    parsed = [(entry, timestamp(entry.get("startedDateTime"))) for entry in entries if isinstance(entry, dict)]
    started = min((when for _, when in parsed if when is not None), default=None)
    session_time = started or datetime.now(UTC)
    session_id = f"{urlsplit(site).hostname}-{session_time.strftime('%Y%m%dT%H%M%S%fZ')}-{scenario}"
    common = dict(
        audit_id=urlsplit(site).hostname, session_id=session_id, site_origin=site, market="" if demo else "FR",
        tool="chrome_devtools_har_allowlist", scenario=scenario,
        started_utc=started.isoformat() if started else "",
    )
    observations = []
    for entry, when in parsed:
        request = entry.get("request")
        if not isinstance(request, dict) or not isinstance(request.get("url"), str):
            continue
        try:
            url = urlsplit(request["url"])
            signal = recognized_request(url, site, demo)
        except ValueError:
            continue
        if signal is None:
            continue
        vendor, signal_type, host, safe_path = signal
        event, consent = recognized_fields(request, url, vendor) if signal_type == "measurement" else ("", "")
        method = request.get("method")
        response = entry.get("response")
        status = response.get("status") if isinstance(response, dict) else None
        phase = "no_choice" if scenario == "no_interaction" else ""
        if choice_time is not None and when is not None:
            phase = "before_choice" if when < choice_time else "after_choice"
        observations.append(dict(
            common, record_type="network", phase=phase, vendor=vendor, signal_type=signal_type,
            observed_utc=when.isoformat() if when else "",
            offset_seconds=round((when - started).total_seconds(), 3) if when and started else "",
            endpoint_host=host, endpoint_path_sanitized=safe_path,
            request_method=method if isinstance(method, str) and method in SAFE_METHODS else "",
            request_status=status if type(status) is int and 100 <= status <= 599 else "",
            event_name=event, consent_signal_summary=consent,
            observation_status="observed", evidence_quality="direct",
        ))
    session = dict(
        common, record_type="session",
        consent_verification="not_attempted" if scenario == "no_interaction" else "inconclusive",
        notes="Network evidence only. Add manual banner, access and saved-choice observations.",
    )
    return session_id, [session, *observations]


def save_capture(raw, args):
    entries = load_capture(raw)
    session_id, rows = convert(entries, args.site, args.scenario, choice_time=args.choice_time, demo=args.demo)
    default_dir = ROOT / "data" / ("experiments" if args.demo else "manual")
    path = args.output or default_dir / f"{session_id}.csv"
    with TEMPLATE.open(encoding="utf-8-sig", newline="") as stream:
        fields = next(csv.reader(stream))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return path, len(rows) - 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, help="Approved site origin, e.g. https://www.example.fr.")
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    parser.add_argument("--choice-time", help="Optional precise choice time in ISO 8601 with time zone.")
    parser.add_argument("--stdin", action="store_true", help="Read a test HAR from stdin instead of the Windows clipboard.")
    parser.add_argument("--demo", action="store_true", help="Recognize the mock endpoint on http://127.0.0.1.")
    parser.add_argument("--output", type=Path, help="Optional new CSV path.")
    args = parser.parse_args()
    try:
        args.site = origin(args.site)
        if args.demo and (urlsplit(args.site).scheme, urlsplit(args.site).hostname) != ("http", "127.0.0.1"):
            raise ValueError("--demo is only for the loopback shop origin.")
        supplied_time = args.choice_time
        args.choice_time = timestamp(supplied_time) if supplied_time else None
        if supplied_time and (args.choice_time is None or args.scenario == "no_interaction"):
            raise ValueError("Specify a precise time with time zone only for a choice scenario.")
        if args.stdin:
            path, count = save_capture(sys.stdin.read(MAX_INPUT + 1), args)
        else:
            path, count = windows_clipboard(lambda raw: save_capture(raw, args))
    except FileExistsError:
        parser.exit(1, "The destination CSV already exists. Use a new --output path.\n")
    except (ValueError, OSError, UnicodeError) as error:
        # Error messages must never quote untrusted HAR content.
        parser.exit(1, (str(error) if type(error) is ValueError else "Could not read or save the local capture.") + "\n")
    print(f"Saved {count} recognized network observations plus a session row to {path}")


if __name__ == "__main__":
    main()
