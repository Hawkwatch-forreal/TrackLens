"""Conservative admission rules for public homepage research."""

import ipaddress
import re
import socket
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

HISTORICAL_BLOCKS = {"decathlon.fr", "sephora.fr", "kiabi.com", "maisonsdumonde.com", "fnac.com"}
HTTP_ACCESS = {401: "authentication_required", 403: "access_denied", 407: "authentication_required",
               429: "rate_limited", 451: "access_restricted"}
ACCESS_ERRORS = {*HTTP_ACCESS.values(), "access_challenge"}
AGENT = "TrackLens"


def retry_until(header, now=None):
    now = now or datetime.now(UTC)
    if header:
        try:
            if header.isdecimal():
                return (now + timedelta(seconds=int(header))).isoformat()
            deadline = parsedate_to_datetime(header)
            if deadline.tzinfo is not None and deadline > now:
                return deadline.astimezone(UTC).isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
    return (now + timedelta(hours=24)).isoformat()


def domain_for(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    labels = host.split(".")
    suffix_length = 3 if ".".join(labels[-2:]) in {"co.uk", "com.fr", "asso.fr", "nom.fr"} else 2
    return ".".join(labels[-suffix_length:])


def blocked_history(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in HISTORICAL_BLOCKS)


def public_https(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return (parts.scheme == "https" and parts.port in {None, 443} and parts.username is None
                and parts.password is None and not parts.query and not parts.fragment
                and bool(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host, re.I)))
    return False


def is_loopback(url):
    host = urlsplit(url).hostname
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_robots(url):
    if not public_https(url):
        return "public_https_required", [], 0, None
    host = urlsplit(url).hostname
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
            return "non_public_address", [], 0, None
        opener = build_opener(NoRedirect())
        request = Request(f"https://{host}/robots.txt", headers={"User-Agent": AGENT})
        with opener.open(request, timeout=12) as response:
            header = response.headers.get("Retry-After")
            if header:
                return "rate_limited", [], 0, retry_until(header)
            body = response.read(512001)
            if len(body) > 512000 or b"<html" in body[:512].lower():
                return "robots_unresolved", [], 0, None
    except HTTPError as exc:
        with exc:
            header = exc.headers.get("Retry-After")
            if exc.code == 429 or header:
                return "rate_limited", [], 0, retry_until(header)
            if exc.code in HTTP_ACCESS:
                return HTTP_ACCESS[exc.code], [], 0, None
            if exc.code in {404, 410}:
                return None, [], 0, None
            return "robots_unresolved", [], 0, None
    except (OSError, URLError, ValueError):
        return "robots_unresolved", [], 0, None
    try:
        rules, delay = parse_robots(body.decode("utf-8-sig"))
    except UnicodeError:
        return "robots_unresolved", [], 0, None
    if not allowed("/", rules) or delay > 120:
        return "robots_disallowed" if delay <= 120 else "robots_delay_out_of_scope", rules, delay, None
    return None, rules, delay, None


def parse_robots(text):
    rules = []
    delay = 0.0
    agents = []
    seen_rule = False
    for line in text.splitlines():
        field, sep, value = line.split("#", 1)[0].strip().partition(":")
        if not sep:
            continue
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if seen_rule:
                agents = []
                seen_rule = False
            agents.append(value.lower())
        elif field in {"allow", "disallow", "crawl-delay", "request-rate"}:
            seen_rule = True
            if not any(agent in {"*", "chrome", "chromium", AGENT.lower()} for agent in agents):
                continue
            if field == "disallow" and value.startswith("/"):
                rules.append(value)
            elif field in {"crawl-delay", "request-rate"}:
                try:
                    if field == "request-rate":
                        requests, period = value.split("/", 1)
                        # The queue sends a single main navigation per session.
                        delay = max(delay, float(period) / float(requests))
                    else:
                        delay = max(delay, float(value))
                except (ValueError, ZeroDivisionError):
                    delay = 121
    return rules, delay


def allowed(path, rules):
    if "%" in path:
        return False
    for rule in rules:
        body = rule.removesuffix("$")
        pattern = re.escape(body).replace(r"\*", ".*") + ("$" if rule.endswith("$") else "")
        if re.match(pattern, path):
            return False
    return True
