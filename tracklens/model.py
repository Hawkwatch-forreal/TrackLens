from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum


class Scenario(StrEnum):
    NO_INTERACTION = "no_interaction"
    REJECT_ALL = "reject_all"
    ACCEPT_ALL = "accept_all"


class Phase(StrEnum):
    BEFORE_ACTION = "before_action"
    AFTER_ACTION_ATTEMPT = "after_action_attempt"


class ConsentStatus(StrEnum):
    NOT_ATTEMPTED = "not_attempted"
    UNAVAILABLE = "unavailable"
    CLICKED = "clicked"
    ACTION_FAILED = "action_failed"


@dataclass(frozen=True)
class RequestSignal:
    vendor: str
    category: str
    signal: str
    resource_type: str


@dataclass(frozen=True)
class CookieMetadata:
    name: str
    domain: str
    http_only: bool
    secure: bool
    same_site: str
    persistent: bool
    partitioned: bool


@dataclass
class ScenarioResult:
    scenario: Scenario
    final_origin: str | None = None
    http_status: int | None = None
    consent_status: ConsentStatus = ConsentStatus.NOT_ATTEMPTED
    consent_route: str | None = None
    error: str | None = None
    retry_after: str | None = None
    requests: Counter[tuple[Phase, RequestSignal]] = field(default_factory=Counter)
    cookies: Counter[tuple[Phase, CookieMetadata]] = field(default_factory=Counter)


@dataclass(frozen=True)
class AuditResult:
    target_origin: str
    started_at: str
    browser_version: str
    locale: str
    timezone: str
    observation_ms: int
    consent_timeout_ms: int
    navigation_timeout_ms: int
    scenarios: list[ScenarioResult]
