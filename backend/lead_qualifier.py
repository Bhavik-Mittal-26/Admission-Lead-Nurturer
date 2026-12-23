import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


LeadTemperature = Literal["HOT", "WARM", "COLD"]
LeadStatus = Literal["Qualified", "Follow Up Warm", "Low Intent"]


class LeadQualificationInput(BaseModel):
    phone: str = Field(min_length=1, max_length=50)
    interested_course: str | None = Field(default=None, max_length=255)
    preferred_city: str | None = Field(default=None, max_length=255)
    admission_intake: str | None = Field(default=None, max_length=255)
    annual_budget: str | None = Field(default=None, max_length=100)
    admission_timeline: str | None = Field(default=None, max_length=255)
    questions_or_concerns: str | None = Field(default=None, max_length=2000)

    @field_validator(
        "phone",
        "interested_course",
        "preferred_city",
        "admission_intake",
        "annual_budget",
        "admission_timeline",
        "questions_or_concerns",
        mode="before",
    )
    @classmethod
    def normalize_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        value = value.strip()
        if value.casefold() in {"", "unknown", "n/a", "na", "not provided"}:
            return None
        return value

    @field_validator("phone")
    @classmethod
    def require_phone(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("A contact phone number is required to update Kipps")
        return value


class MissingInformation(BaseModel):
    field: Literal[
        "interested_course",
        "preferred_city",
        "admission_intake",
        "annual_budget",
        "admission_timeline",
        "questions_or_concerns",
    ]
    value: Literal["unknown"] = "unknown"


class LeadQualificationResult(BaseModel):
    lead_temperature: LeadTemperature
    lead_status: LeadStatus
    confidence: float = Field(ge=0, le=1)
    reasons: list[str]
    missing_information: list[MissingInformation]
    recommended_action: str
    next_question: str | None


class InsufficientQualificationEvidence(Exception):
    def __init__(
        self,
        missing_information: list[MissingInformation],
        next_question: str,
    ) -> None:
        self.missing_information = missing_information
        self.next_question = next_question


_MISSING_QUESTIONS = {
    "interested_course": "Which course are you interested in?",
    "preferred_city": "Which city do you prefer for admission?",
    "admission_intake": "Which admission intake are you targeting?",
    "annual_budget": "What annual budget range should we consider?",
    "admission_timeline": "When are you hoping to begin the admission process?",
    "questions_or_concerns": "What questions or concerns can we help with?",
}

_STRONG_INTEREST = (
    "very interested",
    "strongly interested",
    "keen to join",
    "excited to join",
    "want to enroll",
    "would like to enroll",
    "want to apply",
    "would like to apply",
    "plan to apply",
    "ready to apply",
    "start my application",
    "start my admission process",
    "begin my admission process",
    "start the admission process",
    "begin the admission process",
    "apply as soon as possible",
    "apply now",
)

_LOW_INTENT_PATTERNS = (
    r"\bnot interested(?: in admission)?(?: currently| right now| at this time)?\b",
    r"\bno longer interested\b",
    r"\b(?:do not|don't|does not|doesn't|will not|won't)\s+(?:currently\s+)?plan to apply(?:\s+for admission)?(?:\s+(?:currently|right now|at this time))?\b",
    r"\bno\s+(?:current\s+)?plans?\s+to apply(?:\s+for admission)?\b",
    r"\bno current admission plans\b",
    r"\bnot\s+(?:currently\s+)?planning to apply(?:\s+for admission)?\b",
    r"\bnot applying(?:\s+for admission)?(?:\s+currently)?\b",
    r"\bjust exploring(?: options)?\b",
    r"\bonly exploring(?: options)?\b",
    r"\bexploring options only\b",
    r"\bjust browsing\b",
    r"\bonly browsing\b",
    r"\bdecided not to apply\b",
    r"\bno intention (?:of|to) (?:enrolling|enroll|applying|apply)\b",
    r"\b(?:have|has) no intention of (?:enrolling|applying)\b",
    r"\bno current intention to (?:apply|enroll)\b",
)

_NOT_READY_PATTERNS = (
    r"\bnot ready(?:\s+to apply)?\b",
    r"\bnot prepared to apply\b",
)

_GENUINE_INTEREST = (
    "interested",
    "compare colleges",
    "compare options",
    "understand fees",
    "discuss with my family",
    "discuss with family",
    "talk to my family",
    "more information",
    "more about",
    "before deciding",
    "still deciding",
    "not decided",
    "considering",
    "looking into",
    "want to know",
    "questions about",
)

_NEAR_TERM = (
    "immediately",
    "as soon as possible",
    "this month",
    "next month",
    "within 30 days",
    "within 60 days",
    "within 90 days",
    "next 30 days",
    "next 60 days",
    "next 90 days",
    "now",
)


def _contains_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in text for phrase in phrases)


def _matches_any_pattern(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def _has_positive_strong_interest(text: str) -> bool:
    for phrase in _STRONG_INTEREST:
        for match in re.finditer(rf"\b{re.escape(phrase)}\b", text):
            preceding_text = text[max(0, match.start() - 20):match.start()]
            if re.search(
                r"\b(?:not|never|don't|do not|doesn't|does not|won't|will not)\s+$",
                preceding_text,
            ):
                continue
            return True
    return False


def _timeline_is_near_term(timeline: str) -> bool:
    normalized = timeline.casefold()
    if any(
        re.search(rf"\b{re.escape(phrase)}\b", normalized)
        for phrase in _NEAR_TERM
    ):
        return True

    match = re.search(r"\b(?:within|in|next)\s+([1-3])\s+months?\b", normalized)
    return match is not None


def _timeline_is_long_term(timeline: str) -> bool:
    normalized = timeline.casefold()
    if "next year" in normalized or "next academic year" in normalized:
        return True

    match = re.search(r"\b(?:in|after|within)\s+(\d{1,2})\s+months?\b", normalized)
    return match is not None and int(match.group(1)) >= 6


def qualify_lead(responses: LeadQualificationInput) -> LeadQualificationResult:
    missing = [
        MissingInformation(field=field)
        for field in _MISSING_QUESTIONS
        if getattr(responses, field) is None
    ]
    message = (responses.questions_or_concerns or "").casefold()
    timeline = (responses.admission_timeline or "").casefold()
    intent_text = " ".join(value for value in (message, timeline) if value)
    explicit_low_intent = _matches_any_pattern(
        intent_text,
        _LOW_INTENT_PATTERNS,
    )
    not_ready = _matches_any_pattern(
        intent_text,
        _NOT_READY_PATTERNS,
    )
    strong_interest = _has_positive_strong_interest(intent_text)
    genuine_interest = _contains_any(intent_text, _GENUINE_INTEREST)
    near_term = _timeline_is_near_term(timeline) or _timeline_is_near_term(message)
    direct_contradiction = (
        explicit_low_intent
        and strong_interest
        and near_term
        and _matches_any_pattern(intent_text, _LOW_INTENT_PATTERNS)
    )
    long_term = _timeline_is_long_term(timeline)

    if direct_contradiction:
        temperature: LeadTemperature = "WARM"
        base_confidence = 0.5
        reasons = [
            "The response contains conflicting near-term readiness and no-current-plan statements; clarification is needed."
        ]
        recommended_action = (
            "Confirm the student's current application plan before changing qualification."
        )
    elif explicit_low_intent:
        temperature: LeadTemperature = "COLD"
        base_confidence = 0.85
        reasons = [
            "The response explicitly indicates low current intent, such as only exploring or no plan to apply."
        ]
        recommended_action = (
            "Use low-frequency follow-up and revisit when the student indicates readiness."
        )
    elif not_ready and not genuine_interest:
        temperature = "COLD"
        base_confidence = 0.75
        reasons = ["The student says they are not ready to apply and gives no clear positive-interest signal."]
        recommended_action = (
            "Use low-frequency follow-up and revisit when the student indicates readiness."
        )
    elif not_ready:
        temperature = "WARM"
        base_confidence = 0.65
        reasons = [
            "The student shows interest but says they are not ready yet; follow up to understand timing."
        ]
        recommended_action = (
            "Answer the student's questions and agree on a suitable follow-up time."
        )
    elif strong_interest and near_term:
        temperature = "HOT"
        base_confidence = 0.9
        reasons = [
            "The student explicitly wants to apply or begin admission soon, and the timeline is near-term."
        ]
        recommended_action = "Contact promptly to support the admission application."
    elif strong_interest or genuine_interest:
        temperature = "WARM"
        base_confidence = 0.72 if strong_interest else 0.68
        if strong_interest and not responses.admission_timeline:
            reasons = [
                "The student expresses intent, but no timeline is available to establish near-term readiness."
            ]
        elif long_term:
            reasons = [
                "The student is considering admission but reports a timeline at least six months away."
            ]
        else:
            reasons = [
                "The student shows genuine interest but needs information or time before deciding."
            ]
        recommended_action = (
            "Share relevant admission information and schedule a follow-up."
        )
    else:
        missing_fields = missing or [
            MissingInformation(field="questions_or_concerns")
        ]
        raise InsufficientQualificationEvidence(
            missing_information=missing_fields,
            next_question=(
                "Are you interested in applying for admission, or are you only gathering information at this stage?"
            ),
        )

    confidence = max(0.35, base_confidence - 0.04 * len(missing))
    reasons.append("Annual budget is recorded for context and does not determine temperature.")
    if missing:
        reasons.append("Missing responses are treated as unknown, not inferred.")

    if direct_contradiction:
        next_question = (
            "You expressed near-term readiness but also said you do not plan to apply currently. "
            "Which reflects your current plan?"
        )
    else:
        next_question = _MISSING_QUESTIONS[missing[0].field] if missing else None
    return LeadQualificationResult(
        lead_temperature=temperature,
        lead_status={
            "HOT": "Qualified",
            "WARM": "Follow Up Warm",
            "COLD": "Low Intent",
        }[temperature],
        confidence=round(confidence, 2),
        reasons=reasons,
        missing_information=missing,
        recommended_action=recommended_action,
        next_question=next_question,
    )
