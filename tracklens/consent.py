import re
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from playwright.sync_api import Error, Locator, Page

from .model import ConsentStatus, Scenario


CONSENT_REGIONS = (
    "#onetrust-banner-sdk, #onetrust-pc-sdk, #didomi-host, #CybotCookiebotDialog, "
    ".cky-consent-container, .cky-modal, #tarteaucitronAlertBig, #tarteaucitron, "
    "#axeptio_overlay, .qc-cmp2-container, "
    "[id*='cookie' i][id*='banner' i], [class*='cookie' i][class*='banner' i], "
    "[id*='cookie' i][id*='consent' i], [id*='cookie' i][id*='preferences' i]"
)
CONSENT_TOPIC = re.compile(r"\b(?:cookies?|traceurs?)\b", re.I)


@dataclass(frozen=True)
class Control:
    selectors: str
    labels: re.Pattern[str]


REJECT = Control(
    "#onetrust-reject-all-handler, #didomi-notice-disagree-button, "
    "#CybotCookiebotDialogBodyButtonDecline, [data-cky-tag='reject-button'], "
    "#tarteaucitronAllDenied2, #tarteaucitronAllDenied",
    re.compile(
        r"^(?:tout refuser|refuser tout|refuser (?:tous les )?(?:cookies|traceurs)|"
        r"continuer sans accepter|continuer sans (?:cookies|consentement)|"
        r"uniquement les cookies (?:essentiels|nécessaires)|cookies essentiels uniquement|"
        r"reject all(?: cookies)?|decline all(?: cookies)?|refuse all|"
        r"necessary cookies only|essential cookies only|continue without accepting)$",
        re.I,
    ),
)
ACCEPT = Control(
    "#onetrust-accept-btn-handler, #didomi-notice-agree-button, "
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll, "
    "#CybotCookiebotDialogBodyButtonAccept, [data-cky-tag='accept-button'], "
    "#tarteaucitronAllAllowed2, #tarteaucitronAllAllowed",
    re.compile(
        r"^(?:tout accepter|accepter tout|accepter (?:tous les )?(?:cookies|traceurs)|"
        r"j['’]accepte tout|accept all(?: cookies)?|allow all(?: cookies)?|agree to all)$",
        re.I,
    ),
)
PREFERENCES = Control(
    "#onetrust-pc-btn-handler, #didomi-notice-learn-more-button, "
    "#CybotCookiebotDialogBodyLevelButtonCustomize, [data-cky-tag='settings-button'], "
    "#tarteaucitronPersonalize",
    re.compile(
        r"^(?:personnaliser(?: mes choix)?|param[ée]trer(?: (?:mes|les) cookies)?|"
        r"gérer (?:mes choix|mes préférences|les cookies)|paramètres (?:des cookies|de confidentialité)|"
        r"cookie (?:settings|preferences)|manage (?:cookies|preferences)|customi[sz]e)$",
        re.I,
    ),
)


def find_control(page: Page, control: Control) -> Locator | None:
    explicit = []
    labelled = []
    for frame in page.frames:
        if frame.is_detached():
            continue
        visible = frame.locator(":visible")
        known = frame.locator(control.selectors).and_(visible)
        regions = frame.locator(CONSENT_REGIONS).or_(
            frame.get_by_role("dialog").filter(has_text=CONSENT_TOPIC)
        )
        buttons = regions.get_by_role("button", name=control.labels)
        links = regions.get_by_role("link", name=control.labels)
        try:
            fallback = buttons.or_(links).and_(visible)
            if control is PREFERENCES:
                # Some sites expose the CMP only from a named footer button or link.
                manage = re.compile(r"^(?:(?:gérer|gestion|paramétrer|paramétrage|préférences|paramètres)"
                                    r" (?:de |des |mes |les |de mes |de vos |vos )?cookies|"
                                    r"cookie (?:preferences|settings)|manage cookies)$", re.I)
                footer = frame.get_by_role("button", name=manage).or_(frame.get_by_role("link", name=manage))
                fallback = fallback.or_(footer.and_(visible))
            for locator, matches in ((known, explicit), (fallback, labelled)):
                count = locator.count()
                if count:
                    matches.extend([locator] * min(count, 2))
        except Error:
            if not frame.is_detached():
                raise
    candidates = explicit or labelled
    return candidates[0] if len(candidates) == 1 else None


def global_preference(page: Page, control: Control):
    """Find the overall choice in Didomi's French purpose list."""
    for frame in page.frames:
        host = frame.locator("#didomi-host")
        heading = host.get_by_text(re.compile(r"^vous autorisez\s*:?$", re.I))
        pair = heading.locator("xpath=ancestor::*[count(.//button | .//*[@role='button'])=2][1]")
        name = "Refuser" if control is REJECT else "Accepter"
        option = pair.locator("button, [role=button]").filter(has_text=re.compile(rf"^{name}$", re.I))
        if option.count() == 1 and option.is_visible():
            return option
    return None


def safe_consent_control(locator: Locator) -> bool:
    return locator.evaluate("""el => {
      if (el.matches('button,input') && el.form) return el.type === 'button';
      if (el.matches('a[href]')) return el.getAttribute('href').startsWith('#') &&
        (!el.target || el.target === '_self');
      return true;
    }""", timeout=2000)


def apply_consent(
    page: Page, scenario: Scenario, timeout_ms: int, before_click: Callable[[], None],
    after_select: Callable[[], None] | None = None,
    *, safe_only: bool = False,
) -> tuple[ConsentStatus, str | None]:
    choice = REJECT if scenario == Scenario.REJECT_ALL else ACCEPT
    deadline = monotonic() + timeout_ms / 1000
    route = "direct"
    while True:
        button = find_control(page, choice)
        grouped = None if button is not None else global_preference(page, choice)
        if grouped is not None:
            button = grouped
        if button is not None:
            if safe_only and not safe_consent_control(button):
                return ConsentStatus.UNAVAILABLE, route
            before_click()
            try:
                button.click(timeout=timeout_ms)
                if grouped is not None:
                    if after_select:
                        after_select()
                    save_label = re.compile(r"^(?:enregistrer|sauvegarder|valider|confirmer)(?: (?:mes|vos|les) (?:choix|préférences))?$", re.I)
                    host = grouped.locator("xpath=ancestor::*[@id='didomi-host'][1]")
                    save = host.locator("button, [role=button]").filter(has_text=save_label)
                    if safe_only and not safe_consent_control(save):
                        return ConsentStatus.ACTION_FAILED, route
                    save.click(timeout=timeout_ms)
            except Error:
                return ConsentStatus.ACTION_FAILED, route
            return ConsentStatus.CLICKED, route

        if route == "direct":
            preferences = find_control(page, PREFERENCES)
            if preferences is not None:
                route = "preferences"
                try:
                    if safe_only and not safe_consent_control(preferences):
                        return ConsentStatus.UNAVAILABLE, route
                    preferences.click(timeout=timeout_ms)
                except Error:
                    return ConsentStatus.ACTION_FAILED, route
                deadline = monotonic() + timeout_ms / 1000
                continue

        remaining_ms = int((deadline - monotonic()) * 1000)
        if remaining_ms <= 0:
            return ConsentStatus.UNAVAILABLE, route if route == "preferences" else None
        page.wait_for_timeout(min(100, remaining_ms))
