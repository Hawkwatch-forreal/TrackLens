"""Privacy-minimized observations for a paired homepage and product visit."""
import re
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from playwright.sync_api import Error

from .consent import (ACCEPT, CONSENT_REGIONS, CONSENT_TOPIC, PREFERENCES, REJECT,
                      find_control, global_preference, safe_consent_control)
from .model import ConsentStatus, Scenario, RequestSignal
from .tracking import cookie_metadata


EVENTS = ("view_item", "view_item_list", "select_item", "view_promotion", "select_promotion",
          "view_cart", "add_to_cart", "begin_checkout", "purchase", "productDetail", "productView",
          "product_view", "product_detail", "product.display", "product.view", "ecommerce.detail")
CONSENT_KEYS = ("ad_storage", "analytics_storage", "ad_user_data", "ad_personalization")
AD_COOKIES = {"_fbp", "_fbc", "_gcl_au", "_gcl_aw", "_gcl_dc", "_ttp", "_uetsid", "_uetvid",
              "IDE", "li_fat_id"}
ROOT = Path(__file__).resolve().parents[1]
PILOT_DIR = ROOT / "data" / "pilot"
VENDOR_HOSTS = {
    "criteo.com": "Criteo", "creativecdn.com": "RTB House", "valiuz.com": "Valiuz",
    "adsrvr.org": "The Trade Desk", "mediarithmics.com": "Mediarithmics",
    "casalemedia.com": "Casale Media", "smartadserver.com": "Smart AdServer",
    "sc-static.net": "Snap", "snapchat.com": "Snap", "tiktok.com": "TikTok",
    "doubleclick.net": "Google advertising", "privacy-center.org": "Didomi",
    "didomi.io": "Didomi",
}


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def banner_state(page):
    choices = []
    detected = False
    for frame in page.frames:
        try:
            region = frame.locator(CONSENT_REGIONS).or_(frame.get_by_role("dialog").filter(has_text=CONSENT_TOPIC))
            if region.and_(frame.locator(":visible")).count():
                detected = True
        except Error:
            if not frame.is_detached():
                raise
    for name, control in (("reject_all", REJECT), ("accept_all", ACCEPT), ("preferences", PREFERENCES)):
        button = find_control(page, control)
        if button is None and control is not PREFERENCES:
            button = global_preference(page, control)
        if button is not None:
            choices.append(name)
    return detected or bool({"accept_all", "reject_all"}.intersection(choices)), choices


def network_fields(url, signal):
    parts = urlsplit(url)
    domain = ".".join(parts.hostname.split(".")[-2:])
    query = parse_qs(parts.query)
    fields = {"domain": domain, "vendor": signal.vendor, "category": signal.category,
              "signal": signal.signal, "resource_type": signal.resource_type}
    if signal.vendor.startswith("Google"):
        gcs = query.get("gcs", [""])[0]
        if gcs:
            fields["gcs"] = gcs if re.fullmatch("G1[01-]{2}", gcs) else "present"
        if "gcd" in query:
            fields["gcd"] = "present"
        event = query.get("en", [""])[0]
        if signal.vendor == "Google Analytics" and event in EVENTS:
            fields["event"] = event
    return fields


def access_problem(page):
    # Evaluate fixed indicators in the browser so challenge IDs never enter the dataset.
    return page.evaluate(r"""() => {
      const t = (document.body?.innerText || '').slice(0, 4000);
      if (/^(access denied|request rejected|forbidden|403 forbidden)/i.test(t.trim())
          || /you (have been|are) blocked|vous (avez été|êtes) bloqué|automated access (is )?(blocked|denied)/i.test(t)) return 'access_denied';
      if (/^(unauthorized|authentication required|authentification requise|connexion requise)/i.test(t.trim())
          || (document.querySelector('input[type=password]') &&
              /^\s*(se connecter|connexion|sign in|login|log in)\s*$/i.test(document.title)))
        return 'authentication_required';
      if (/verify (that )?you are human|vérifi(?:ez|er) que vous êtes humain|unusual traffic|press (and|&) hold|confirmez que vous êtes un humain|enable js and disable any ad blocker/i.test(t)
          || (/just a moment|un instant|attention required/i.test(document.title) && t.length < 1500))
        return 'access_challenge';
      if (!t.trim() && !document.querySelector('main, h1') && !document.querySelector('iframe'))
        return 'empty_document';
      return '';
    }""")


class PilotSession:
    def __init__(self, company, scenario, home, product, run_kind="primary", folder=PILOT_DIR,
                 entry_page="homepage"):
        self.base = dict(company=company, scenario=scenario.value, session_id=uuid4().hex,
                         run_kind=run_kind)
        self.scenario = scenario
        self.home = home
        self.product = product
        self.folder = folder
        self.started_at = now()
        self.entry_page = entry_page
        self.page_type = entry_page
        self.rows = []
        self.network = Counter()
        self.snapshots = {}
        self.product_status = "not_visited"
        self.verification = "not_attempted"
        self.cursor = 0
        self.measuring = True
        self.selection = {}

    def capture_selection(self, page, checkpoint):
        state = {}
        for label, control in (("reject_all", REJECT), ("accept_all", ACCEPT)):
            button = global_preference(page, control)
            if button is None:
                continue
            state[label] = button.evaluate("""b => ({
              pressed: b.getAttribute('aria-pressed') || b.getAttribute('aria-checked') || '',
              highlight: b.classList.contains('didomi-button-highlight') ||
                b.classList.contains('didomi-components-toggleswitch--checked'),
              color: getComputedStyle(b).backgroundColor
            })""")
        self.selection[checkpoint] = state
        self.photo(page, checkpoint)
        for label, item in state.items():
            self.add("control_state", checkpoint=checkpoint, choices=label,
                     control_pressed=item["pressed"], control_highlight=item["highlight"], control_color=item["color"])

    def add(self, kind, **fields):
        row = {**self.base, "record_type": kind, "page": self.page_type, "timestamp": now(), **fields}
        self.rows.append({key: value for key, value in row.items() if value is not None and value != ""})

    def request(self, phase, signal, url, resource_type):
        if signal is None:
            parts = urlsplit(url)
            host = (parts.hostname or "").rstrip(".")
            domain = ".".join(host.split(".")[-2:])
            if parts.scheme not in {"https", "http"} or domain not in VENDOR_HOSTS:
                return
            signal = RequestSignal(VENDOR_HOSTS[domain], "unclassified", "vendor_host_contact", resource_type)
        fields = tuple(network_fields(url, signal).items())
        self.network[self.page_type, phase.value, fields] += 1

    def check_page(self, page):
        hostname = urlsplit(page.url).hostname or ""
        if hostname.removeprefix("www.") != urlsplit(self.home).hostname.removeprefix("www."):
            return "external_redirect"
        return access_problem(page) or None

    def product_confirmed(self, page):
        return page.evaluate("""() => [...document.querySelectorAll('script[type="application/ld+json"]')]
          .some(s => /"@type"\\s*:\\s*"Product(?:Group)?"/i.test(s.textContent))
          || !!document.querySelector('meta[property="og:type"][content*="product" i]')
          || /ajouter au (?:panier|sac)|ajout au panier/i.test(document.body?.innerText || '')""")

    def snapshot(self, page, checkpoint, phase):
        observed, choices = banner_state(page)
        self.snapshots[self.page_type, checkpoint] = (observed, choices)
        cmp = page.evaluate("""() => [
          ['Didomi', window.Didomi || document.querySelector('#didomi-host')],
          ['Cookiebot', window.Cookiebot || document.querySelector('#CybotCookiebotDialog')],
          ['OneTrust', window.OneTrust || document.querySelector('#onetrust-banner-sdk')],
          ['CookieYes', document.querySelector('.cky-consent-container, #cookieyes')],
          ['Axeptio', window.axeptioSDK || document.querySelector('#axeptio_overlay')],
          ['tarteaucitron', window.tarteaucitron || document.querySelector('#tarteaucitronAlertBig')]
        ].filter(([, detected]) => detected).map(([name]) => name)""")
        self.add("banner", checkpoint=checkpoint, banner_observed=observed, choices="|".join(choices),
                 cmp="|".join(cmp))
        counts = page.evaluate("""() => {
          try {
            const purposes = window.Didomi?.getCurrentUserStatus?.()?.purposes;
            if (!purposes) return null;
            const values = Object.values(purposes);
            return [values.filter(p=>p.enabled===true).length, values.filter(p=>p.enabled===false).length];
          } catch { return null; }
        }""")
        if counts:
            self.add("cmp_state", checkpoint=checkpoint, enabled_purposes=counts[0], disabled_purposes=counts[1])
        self.photo(page, checkpoint)
        for cookie, count in Counter(cookie_metadata(c) for c in page.context.cookies()).items():
            self.add("cookie", checkpoint=checkpoint, phase=phase.value, count=count,
                     advertising_cookie=cookie.name in AD_COOKIES, **asdict(cookie))
        data = page.evaluate("""([start, events, keys]) => {
          const dl = window.dataLayer;
          const rows = [];
          if (!Array.isArray(dl)) return [0, rows];
          for (const entry of dl.slice(start > dl.length ? 0 : start)) {
            if (!entry || typeof entry !== 'object') continue;
            const name = entry.event || (entry[0] === 'event' && entry[1]);
            if (events.includes(name)) rows.push({event:name});
            if (entry[0] === 'consent' && ['default','update'].includes(entry[1])) {
              for (const key of keys) {
                const state = entry[2]?.[key];
                if (state === 'granted' || state === 'denied')
                  rows.push({consent_command:entry[1], consent_key:key, consent_state:state});
              }
            }
          }
          return [dl.length, rows];
        }""", [self.cursor, EVENTS, CONSENT_KEYS])
        self.cursor, records = data
        for record in records:
            self.add("data_layer", checkpoint=checkpoint, phase=phase.value, **record)

    def photo(self, page, checkpoint):
        relative = Path("screenshots") / self.base["session_id"] / f"{self.page_type}-{checkpoint}.png"
        target = self.folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Mask personal inputs and lines containing IP addresses or challenge references.
            masks = []
            pattern = re.compile(r"(?:\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b|"
                                 r"\b[0-9a-f]{12,}\b|errors\.edgesuite\.net|reference\s*(?:#|id)|ray id|request id|"
                                 r"\b(?:[0-9a-f]{1,4}:){2,}[0-9a-f:]+|(?:votre|your) ip)", re.I)
            for frame in page.frames:
                masks.extend([frame.locator("input,textarea,[contenteditable=true]"),
                              frame.get_by_text(pattern)])
            page.screenshot(path=target, timeout=6000, mask=masks, mask_color="#555555")
            self.add("screenshot", checkpoint=checkpoint, screenshot=relative.as_posix())
        except Error:
            self.add("limitation", checkpoint=checkpoint, error="screenshot_unavailable")

    def visit_product(self, page, result, phase, observation_ms, navigation_timeout_ms, consent_timeout_ms):
        if result.consent_status == ConsentStatus.CLICKED:
            before = self.snapshots.get((self.entry_page, "choice"), self.snapshots[self.entry_page, "before"])
            after = self.snapshots[self.entry_page, "outcome"]
            self.verification = ("ui_dismissed" if before[0] and not after[0]
                                 else "click_unverified")
        if self.verification == "ui_dismissed":
            self.verify_choice(page, consent_timeout_ms)
        if self.entry_page == "product":
            self.product_status = "loaded" if self.product_confirmed(page) else "product_unverified"
            return
        if self.scenario != Scenario.NO_INTERACTION and self.verification != "saved_choice_verified":
            self.product_status = "skipped_unverified_choice"
            return
        if not self.product:
            self.product_status = "no_product_selected"
            return
        self.page_type = "product"
        self.measuring = True
        self.cursor = 0
        self.product_status = "navigation_error"
        try:
            response = page.goto(self.product, wait_until="domcontentloaded", timeout=navigation_timeout_ms)
            page.wait_for_timeout(observation_ms)
            status = response.status if response else None
            self.product_status = self.check_page(page) or ("loaded" if status and status < 400 else "http_error")
            if self.product_status == "loaded":
                # A redirect to a category/home page cannot validate a product view.
                if not self.product_confirmed(page):
                    self.product_status = "product_unverified"
            self.add("navigation", url=self.product, http_status=status, outcome=self.product_status)
            self.snapshot(page, "observed", phase)
        except Error as exc:
            detail = re.search(r"net::ERR_[A-Z0-9_]+", str(exc))
            self.add("navigation", url=self.product, outcome=self.product_status,
                     error=detail.group() if detail else "product_navigation_or_capture_error")
            self.photo(page, "error")

    def verify_choice(self, page, consent_timeout_ms):
        self.verification = "saved_choice_unverified"
        cookie_categories = page.evaluate("""() => {
          const cmp = window.Cookiebot;
          if (cmp?.hasResponse !== true || !cmp.consent) return null;
          const values = ['preferences', 'statistics', 'marketing'].map(k => cmp.consent[k]);
          return values.every(v => typeof v === 'boolean') ? values : null;
        }""")
        if cookie_categories is not None:
            enabled = sum(cookie_categories)
            self.add("cmp_state", checkpoint="outcome", cmp="Cookiebot",
                     enabled_purposes=enabled, disabled_purposes=len(cookie_categories) - enabled)
            expected = len(cookie_categories) if self.scenario == Scenario.ACCEPT_ALL else 0
            self.verification = "saved_choice_verified" if enabled == expected else "saved_choice_mismatch"
            return
        preferences = find_control(page, PREFERENCES)
        if preferences is None:
            return
        self.measuring = False
        try:
            if getattr(self, "strict_access", False) and not safe_consent_control(preferences):
                return
            preferences.click(timeout=consent_timeout_ms)
            page.wait_for_timeout(500)
            self.capture_selection(page, "reopened")
        except Error:
            self.add("limitation", checkpoint="reopened", error="consent_readback_unavailable")
            return
        states = self.selection["reopened"]
        requested = self.scenario.value
        other = "accept_all" if requested == "reject_all" else "reject_all"
        if requested in states and other in states:
            def active(choice):
                return states[choice]["pressed"] == "true" or states[choice]["highlight"]

            if active(requested) and not active(other):
                self.verification = "saved_choice_verified"
            elif active(other) and not active(requested):
                self.verification = "saved_choice_mismatch"

    def finish(self, page, result, phase):
        if page is not None and result.error and not self.snapshots:
            try:
                self.snapshot(page, "error", phase)
            except Error:
                self.photo(page, "error")
        for (page_type, event_phase, fields), count in self.network.items():
            self.add("request", page=page_type, phase=event_phase, count=count, **dict(fields))
        outcome = "successful"
        if self.verification == "saved_choice_mismatch" or result.error:
            outcome = "failed"
        elif self.scenario != Scenario.NO_INTERACTION and self.verification != "saved_choice_verified":
            outcome = "inconclusive"
        elif (self.entry_page == "product" or self.product) and self.product_status != "loaded":
            outcome = "partial"
        if self.entry_page == "product" and result.error:
            self.product_status = result.error
        self.add("session", page=self.entry_page, url=self.product if self.entry_page == "product" else self.home,
                 started_at=self.started_at,
                 http_status=result.http_status, consent_status=result.consent_status.value,
                 consent_route=result.consent_route, verification=self.verification,
                 outcome=outcome, error=result.error,
                 product_outcome=self.product_status, product_url=self.product)

