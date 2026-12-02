import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from playwright.sync_api import Cookie

from .model import CookieMetadata, RequestSignal


@dataclass(frozen=True)
class RequestRule:
    domains: tuple[str, ...]
    path: re.Pattern[str]
    vendor: str
    category: str
    signal: str


RULES = (
    RequestRule(("sc-static.net",), re.compile(r"/scevent\.min\.js"),
                "Snap Pixel", "advertising", "loader"),
    RequestRule(("analytics.tiktok.com",), re.compile(r"/i18n/pixel/events\.js"),
                "TikTok Pixel", "advertising", "loader"),
    RequestRule(("googletagmanager.com",), re.compile(r"/gtm\.js|/ns\.html"),
                "Google Tag Manager", "tag_manager", "loader"),
    RequestRule(("googletagmanager.com",), re.compile(r"/gtag/js"),
                "Google tag", "tag_manager", "loader"),
    RequestRule(("google-analytics.com",), re.compile(r"/(?:g/|j/|r/|mp/)?collect/?"),
                "Google Analytics", "analytics", "measurement"),
    RequestRule(("google-analytics.com",), re.compile(r"/(?:analytics|ga)\.js"),
                "Google Analytics", "analytics", "loader"),
    RequestRule(("googleadservices.com", "google.com", "google.fr", "doubleclick.net"),
                re.compile(r"/pagead/(?:1p-|viewthrough)?(?:conversion|user-list)(?:/.*)?"),
                "Google Ads", "advertising", "measurement"),
    RequestRule(("doubleclick.net",), re.compile(r"/(?:activity|activityi)(?:[;/].*)?"),
                "Google Floodlight", "advertising", "measurement"),
    RequestRule(("connect.facebook.net",), re.compile(r"/[\w-]+/fbevents\.js"),
                "Meta Pixel", "advertising", "loader"),
    RequestRule(("facebook.com",), re.compile(r"/tr/?"),
                "Meta Pixel", "advertising", "measurement"),
    RequestRule(("bat.bing.com",), re.compile(r"/bat\.js"),
                "Microsoft UET", "advertising", "loader"),
    RequestRule(("bat.bing.com",), re.compile(r"/action/[\w.-]+"),
                "Microsoft UET", "advertising", "measurement"),
    RequestRule(("clarity.ms",), re.compile(r"/(?:tag/[\w-]+|s/[^/]+/clarity\.js)"),
                "Microsoft Clarity", "analytics", "loader"),
    RequestRule(("clarity.ms",), re.compile(r"/collect/?"),
                "Microsoft Clarity", "analytics", "measurement"),
    RequestRule(("analytics.tiktok.com",), re.compile(r"/i18n/pixel/(?:events|sdkid)/[^/]+"),
                "TikTok Pixel", "advertising", "loader"),
    RequestRule(("analytics.tiktok.com",), re.compile(r"/(?:i18n/)?pixel/(?:track|batch)/?"),
                "TikTok Pixel", "advertising", "measurement"),
    RequestRule(("snap.licdn.com",), re.compile(r"/li\.lms-analytics/insight\.min\.js"),
                "LinkedIn Insight Tag", "advertising", "loader"),
    RequestRule(("px.ads.linkedin.com",), re.compile(r"/collect/?"),
                "LinkedIn Insight Tag", "advertising", "measurement"),
)

KNOWN_COOKIE_NAMES = frozenset({
    "_ga", "_gid", "_gat", "_gcl_au", "_gcl_aw", "_gcl_dc",
    "_fbp", "_fbc", "_ttp", "_uetvid", "_uetsid", "_clck", "_clsk",
    "MUID", "li_fat_id", "IDE", "test_cookie",
    "OptanonConsent", "OptanonAlertBoxClosed", "CookieConsent",
    "didomi_token", "euconsent-v2", "cookieyes-consent",
})
PREFIXED_COOKIE_NAMES = ("_ga_", "_gat_", "_hjSessionUser_", "_hjSession_")


def classify_request(url: str, resource_type: str) -> RequestSignal | None:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not host:
        return None
    for rule in RULES:
        if (
            any(host == domain or host.endswith("." + domain) for domain in rule.domains)
            and rule.path.fullmatch(parts.path)
        ):
            return RequestSignal(rule.vendor, rule.category, rule.signal, resource_type)
    return None


def cookie_metadata(cookie: Cookie) -> CookieMetadata:
    name = cookie["name"]
    if name not in KNOWN_COOKIE_NAMES:
        name = next(
            (prefix + "*" for prefix in PREFIXED_COOKIE_NAMES if name.startswith(prefix)),
            "(unclassified)",
        )
    return CookieMetadata(
        name=name,
        domain=cookie["domain"],
        http_only=cookie["httpOnly"],
        secure=cookie["secure"],
        same_site=cookie["sameSite"],
        persistent=cookie["expires"] > 0,
        partitioned=bool(cookie.get("partitionKey")),
    )
