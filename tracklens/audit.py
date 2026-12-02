from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit
import re
from time import sleep

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Error,
    Request,
    TimeoutError,
    sync_playwright,
)

from .consent import apply_consent
from .access import ACCESS_ERRORS, HTTP_ACCESS, retry_until
from .model import AuditResult, Phase, Scenario, ScenarioResult
from .tracking import classify_request, cookie_metadata


def origin_for(url: str) -> str:
    if any(character.isspace() or character == "\\" for character in url):
        raise ValueError("Provide an HTTP(S) URL with any spaces encoded.")
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname
        or parts.username is not None or parts.password is not None
    ):
        raise ValueError("Provide an absolute HTTP(S) URL without credentials.")
    host = parts.hostname.encode("idna").decode("ascii")
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if parts.scheme == "https" else 80
    port = "" if parts.port in {None, default_port} else f":{parts.port}"
    return f"{parts.scheme}://{host}{port}"


def _record_cookies(context: BrowserContext, result: ScenarioResult, phase: Phase) -> None:
    snapshot = Counter((phase, cookie_metadata(cookie)) for cookie in context.cookies())
    result.cookies |= snapshot


def _run_scenario(
    browser: Browser, url: str, scenario: Scenario, *, locale: str, timezone: str,
    observation_ms: int, consent_timeout_ms: int, navigation_timeout_ms: int, evidence=None,
) -> ScenarioResult:
    result = ScenarioResult(scenario)
    phase = Phase.BEFORE_ACTION
    context = None
    page = None
    stage = "browser"
    crashed = False

    def page_crashed(_page):
        nonlocal crashed
        crashed = True

    def observe_request(request: Request) -> None:
        if evidence and not evidence.measuring:
            return
        signal = classify_request(request.url, request.resource_type)
        if signal is not None:
            result.requests[phase, signal] += 1
        if evidence:
            evidence.request(phase, signal, request.url, request.resource_type)

    def before_click() -> None:
        nonlocal phase
        if strict:
            result.error = evidence.check_page(page)
            if result.error:
                raise Error("Consent interaction stopped after an access restriction.")
        _record_cookies(context, result, Phase.BEFORE_ACTION)
        if evidence:
            evidence.snapshot(page, "choice", phase)
        phase = Phase.AFTER_ACTION_ATTEMPT

    try:
        context = browser.new_context(locale=locale, timezone_id=timezone, accept_downloads=False)
        context.on("request", observe_request)
        page = context.new_page()
        page.on("crash", page_crashed)
        strict = evidence and getattr(evidence, "strict_access", False)
        if strict:
            evidence.install_guard(page)
        stage = "navigation"
        response = page.goto(url, wait_until="domcontentloaded", timeout=navigation_timeout_ms)
        stage = "http"
        if response is not None:
            result.http_status = response.status
            header = response.header_value("retry-after") if strict else None
            if strict and (header or response.status == 429):
                result.retry_after = retry_until(header)
                result.error = "rate_limited"
                return result
        if response is None or response.status >= 400:
            result.error = "no_http_response" if response is None else "http_error"
            if evidence and response is not None:
                result.error = HTTP_ACCESS.get(response.status, f"http_{response.status}")
            return result

        if strict:
            result.error = evidence.check_page(page)
            if result.error in ACCESS_ERRORS:
                return result

        stage = "observation"
        page.wait_for_timeout(observation_ms)
        _record_cookies(context, result, phase)
        if evidence:
            result.error = evidence.check_page(page)
            if strict:
                if result.error:
                    return result
                evidence.page_accessible = True
            evidence.snapshot(page, "before", phase)
            if result.error:
                return result
        if scenario != Scenario.NO_INTERACTION:
            stage = "consent"
            result.consent_status, result.consent_route = apply_consent(
                page, scenario, consent_timeout_ms, before_click,
                (lambda: evidence.capture_selection(page, "selected")) if evidence else None,
                safe_only=bool(strict),
            )
            if phase == Phase.AFTER_ACTION_ATTEMPT:
                stage = "observation"
                page.wait_for_timeout(observation_ms)
        if evidence:
            if scenario != Scenario.NO_INTERACTION:
                result.error = evidence.check_page(page)
                if result.error:
                    return result
                evidence.snapshot(page, "outcome", phase)
            evidence.visit_product(page, result, phase, observation_ms, navigation_timeout_ms, consent_timeout_ms)
    except TimeoutError:
        result.error = f"{stage}_timeout"
    except Error as exc:
        result.error = result.error or f"{stage}_error"
        if evidence:
            match = re.search(r"net::ERR_[A-Z0-9_]+", str(exc))
            if match:
                result.error = match.group()
    finally:
        if crashed or not browser.is_connected():
            result.error = "browser_crash" if crashed else "browser_disconnected"
        if page is not None:
            try:
                result.final_origin = origin_for(page.url)
            except ValueError:
                pass
        if context is not None:
            try:
                _record_cookies(context, result, phase)
            except Error:
                result.error = result.error or "cookie_capture_error"
            try:
                if evidence:
                    evidence.finish(page, result, phase)
            finally:
                try:
                    context.close()
                except Error:
                    result.error = result.error or "context_close_error"
        elif evidence:
            evidence.finish(None, result, phase)
    return result


def audit_page(
    url: str, *, locale: str = "fr-FR", timezone: str = "Europe/Paris",
    observation_ms: int = 2_500, consent_timeout_ms: int = 3_000,
    navigation_timeout_ms: int = 20_000, evidence_factory=None,
    scenarios_to_run=tuple(Scenario), session_gap_s: float = 0,
) -> AuditResult:
    target_origin = origin_for(url)
    if min(observation_ms, consent_timeout_ms, navigation_timeout_ms) <= 0:
        raise ValueError("Audit timings must be positive.")
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    with sync_playwright() as playwright, playwright.chromium.launch(chromium_sandbox=True) as browser:
        scenarios = []
        for scenario in scenarios_to_run:
            if scenarios and session_gap_s:
                sleep(session_gap_s)
            evidence = evidence_factory(scenario) if evidence_factory else None
            row = _run_scenario(
                browser, url, scenario, locale=locale, timezone=timezone,
                observation_ms=observation_ms, consent_timeout_ms=consent_timeout_ms,
                navigation_timeout_ms=navigation_timeout_ms, evidence=evidence,
            )
            scenarios.append(row)
            if evidence and row.http_status == 429:
                break
        return AuditResult(
            target_origin, started_at, browser.version, locale, timezone,
            observation_ms, consent_timeout_ms, navigation_timeout_ms, scenarios,
        )
