"""Level A/B observations with a homepage boundary and minimized evidence."""

import re
from urllib.parse import urlsplit

from playwright.sync_api import Error

from .access import allowed, domain_for, retry_until
from .evidence import PilotSession, VENDOR_HOSTS


class ResearchSession(PilotSession):
    def __init__(self, *args, rules=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.rules = rules
        self.strict_access = True
        self.denied_navigation = None
        self.page_accessible = False
        self.page_observed = False
        self.navigation_count = 0
        self.rate_deadline = None

    def install_guard(self, page):
        # Document request interception includes redirect hops before Chromium sends them.
        cdp = page.context.new_cdp_session(page)
        main_frame = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        origin = urlsplit(self.home)

        def watch_rate(response):
            parts = urlsplit(response.url)
            if parts.netloc != origin.netloc or response.status not in {429, 503}:
                return
            header = response.header_value("retry-after")
            if response.status == 429 or header:
                self.rate_deadline = retry_until(header)

        def intercept(event):
            request_id = event["requestId"]
            parts = urlsplit(event["request"]["url"])
            if parts.netloc == origin.netloc and self.rate_deadline:
                cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})
                return
            if event["frameId"] == main_frame:
                locale_page = re.fullmatch(r"/fr(?:[-_/]fr)?/?", parts.path, re.I)
                same_origin = (parts.scheme, parts.netloc) == (origin.scheme, origin.netloc)
                # Permit the homepage and one hard-coded French locale redirect.
                eligible = (same_origin and not parts.query and not parts.fragment
                            and (parts.path in {"", "/"} or locale_page)
                            and event["request"]["method"] == "GET"
                            and allowed(parts.path or "/", self.rules))
                if eligible:
                    self.navigation_count += 1
                    eligible = self.navigation_count <= 2
                if not eligible:
                    self.denied_navigation = "navigation_outside_reviewed_scope"
                    cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})
                    return
            cdp.send("Fetch.continueRequest", {"requestId": request_id})

        cdp.on("Fetch.requestPaused", intercept)
        page.on("response", watch_rate)
        page.context.on("page", lambda new_page: new_page.close())
        cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]})

    def check_page(self, page):
        if self.rate_deadline:
            return "rate_limited"
        return super().check_page(page)

    def snapshot(self, page, checkpoint, phase):
        super().snapshot(page, checkpoint, phase)
        if checkpoint == "before":
            self.page_observed = True

    def add(self, kind, **fields):
        if kind == "cookie":
            domain = fields["domain"].lstrip(".")
            family = domain_for(f"https://{domain}")
            if family == domain_for(self.home) or family in VENDOR_HOSTS:
                fields["domain"] = family
            else:
                fields["domain"] = "(other domain)"
        elif kind == "control_state":
            fields.pop("control_color", None)
            if fields.get("control_pressed") not in {"true", "false"}:
                fields.pop("control_pressed", None)
        elif kind == "request" and ("gcs" in fields or "gcd" in fields):
            fields["consent_signal_class"] = ("denied_google_storage" if fields.get("gcs") == "G100"
                                              else "google_consent_parameters")
        super().add(kind, **fields)

    def photo(self, page, checkpoint):
        # Pixel capture can contain page-provided personal data. Research uses structured evidence.
        return

    def finish(self, page, result, phase):
        if self.rate_deadline:
            result.error = "rate_limited"
            result.retry_after = self.rate_deadline
        elif self.denied_navigation:
            result.error = self.denied_navigation
        if not self.page_observed:
            page = None
            self.network.clear()
        super().finish(page, result, phase)
        summary = self.rows[-1]
        summary["accessible"] = self.page_accessible
        summary["observed"] = self.page_observed
        summary["evidence_quality"] = ("partial" if self.page_observed and result.error else
                                       "structured" if self.page_observed else "unavailable")
        if result.retry_after:
            summary["retry_after"] = result.retry_after
        if self.page_observed and result.error:
            summary["outcome"] = "partial"
