
from datetime import date, time
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Priority(StrEnum):
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class Scope(StrEnum):
    RESERVATION = "reservation"
    UNIT = "unit"


class Team(StrEnum):
    SUPPORT = "guest_support"
    HOUSEKEEPING = "housekeeping"
    MAINTENANCE = "maintenance"
    SAFETY = "safety"
    BILLING = "billing"
    ARBIO_GUEST = "guest_comm_de_at"
    ARBIO_PM_DE = "property_management_de"
    ARBIO_PM_AT = "property_management_at"
    ARBIO_EXPERIENCE = "guest_experience"
    ARBIO_CENTRAL = "central_ops"
    ARBIO_FINOPS = "finops"
    ARBIO_CLEAN_DE = "cleancrew_berlin"
    ARBIO_CLEAN_AT = "sauber_co_wien"


class ActionType(StrEnum):
    CLARIFY = "request_clarification"
    REVIEW = "request_human_review"
    TROUBLESHOOT = "guide_troubleshooting"
    TICKET = "recommend_ticket"
    ESCALATE = "escalate_to_human"


class ContextField(StrEnum):
    RESERVATION = "reservation_id"
    UNIT = "unit_id"
    AMENITIES = "amenities"


class Trigger(StrEnum):
    ALWAYS = "always"
    PERSISTS = "issue_persists"
    DANGER = "physical_danger"
    AUTH_UNVERIFIED = "authorization_unverified"


class Evidence(StrEnum):
    GUEST = "guest_confirmation"
    STAFF = "staff_verification"
    SAFETY = "staff_safety_clearance"
    BILLING = "approved_billing_decision"


class MockRoute(StrEnum):
    SENT = "request_sent"
    CONTACT = "contact_support"
    UNSPECIFIED = "unspecified"


class ValidationStatus(StrEnum):
    PENDING = "mentor_validation_required"


class ResolutionCondition(StrictModel):
    evidence: Evidence
    criterion: str = Field(min_length=1)


class RuleProvenance(StrictModel):
    source_reference: str = Field(min_length=1)
    source_observation: str = Field(min_length=1)
    mock_route: MockRoute
    operational_policy: Literal["proposed_demo"]
    validation_status: ValidationStatus
    documented_workflow: str | None = None
    documented_reference: str | None = None


URGENT_ISSUES = {
    "water_leak", "unable_to_enter", "lock_failure", "smoke_alarm", "physical_danger"
}


class PlaybookRule(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9_-]+$")
    issue_type: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    description: str = Field(min_length=1)
    team: Team
    priority: Priority
    scope: Scope
    required_context: set[ContextField]
    initial_action: ActionType
    ticket_required: bool
    troubleshooting_steps: list[str]
    escalation_conditions: set[Trigger]
    escalation_team: Team
    human_approval_required: bool
    guest_response_guidance: str = Field(min_length=1)
    resolution_conditions: list[ResolutionCondition] = Field(min_length=1)
    deduplication_policy: Scope
    provenance: RuleProvenance

    @model_validator(mode="after")
    def guardrails(self):
        scope_field = ContextField(self.scope.value + "_id")
        if scope_field not in self.required_context or self.scope != self.deduplication_policy:
            raise ValueError("Required context and deduplication must match ticket scope")
        if self.initial_action == ActionType.TICKET and not self.ticket_required:
            raise ValueError("Ticket recommendations require ticket_required")
        evidence = {condition.evidence for condition in self.resolution_conditions}
        if self.issue_type in URGENT_ISSUES:
            if (
                self.initial_action != ActionType.ESCALATE
                or self.priority != Priority.URGENT
                or Trigger.ALWAYS not in self.escalation_conditions
                or Evidence.SAFETY not in evidence
                or not self.human_approval_required
                or self.troubleshooting_steps
            ):
                raise ValueError("Urgent rules require immediate escalation and staff safety clearance")
        if self.issue_type == "payment_dispute" and (
            self.initial_action != ActionType.REVIEW
            or Evidence.BILLING not in evidence
            or not self.human_approval_required
        ):
            raise ValueError("Payment disputes require a human billing decision")
        return self


class Playbook(StrictModel):
    version: Literal[1]
    rules: list[PlaybookRule] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_rules(self):
        ids = {rule.id for rule in self.rules}
        issues = {rule.issue_type for rule in self.rules}
        if len(ids) != len(self.rules) or len(issues) != len(self.rules):
            raise ValueError("Duplicate rule IDs or issue types")
        missing = (URGENT_ISSUES | {"unknown", "payment_dispute"}) - issues
        if missing:
            raise ValueError(f"Required fallback and safety rules missing: {sorted(missing)}")
        fallback = next(rule for rule in self.rules if rule.issue_type == "unknown")
        if fallback.ticket_required or fallback.initial_action != ActionType.CLARIFY:
            raise ValueError("Unknown issues must ask for clarification")
        return self


class IssueClassification(StrictModel):
    issue_type: str
    matched_signals: list[str]


class ConversationContext(StrictModel):
    id: int
    status: str
    message_count: int


class ReservationContext(StrictModel):
    reservation_id: int
    reference: str
    unit_id: int
    unit_name: str
    status: str
    check_in: date
    check_out: date
    check_in_time: time | None = None
    check_out_time: time | None = None
    timezone: str | None = None
    provenance: Literal["arbio_mock", "synthetic_demo", "database", "arbio_bbh_2026"]
    amenities: list[str]
    source_policies: list[str]
    conversations: list[ConversationContext]
    access_authorized: Literal[False] = False


class EscalationDecision(StrictModel):
    required: bool
    team: Team | None = None
    reasons: list[Trigger]


class ActionPlan(StrictModel):
    issue_type: str
    rule_id: str
    action: ActionType
    team: Team
    priority: Priority
    scope: Scope
    ticket_required: bool
    human_review_required: bool
    human_approval_required: bool
    rationale: list[str]
    missing_information: list[ContextField]
    escalation: EscalationDecision
    resolution_conditions: list[ResolutionCondition]
    guest_response_guidance: str
    troubleshooting_steps: list[str]


class ResolutionDecision(StrictModel):
    ready_for_review: bool
    missing_evidence: list[ResolutionCondition]
    automatic_resolution: Literal[False] = False


class EvaluateRequest(StrictModel):
    reservation_id: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=2000)


class EvaluationResult(StrictModel):
    reservation_id: int
    classifications: list[IssueClassification]
    plans: list[ActionPlan]
    message_status: Literal["evaluated", "no_active_issue_detected"]
