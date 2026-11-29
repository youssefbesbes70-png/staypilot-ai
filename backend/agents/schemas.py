
from typing import Literal

from pydantic import Field

from ..playbook_schemas import StrictModel


class Hypothesis(StrictModel):
    issue_type: str = Field(pattern=r"^[a-z_]{1,60}$")
    intent: Literal["report", "ongoing", "recurrence", "resolved", "question"]
    evidence: str = Field(min_length=1, max_length=150)
    urgency_signal: bool
    ticket_reference: str | None = Field(default=None, pattern=r"^SP-\d{5,}$")


class Understanding(StrictModel):
    language: Literal["en", "de", "it", "fr", "es", "other"]
    intent: Literal["issue", "followup", "question", "human_handoff"]
    issues: list[Hypothesis] = Field(max_length=6)
    needs_clarification: bool
    missing: list[Literal["affected_issue", "location", "symptoms", "timing", "attempts", "none"]] = Field(max_length=5)
    acknowledgement: Literal["concern", "update", "question"]
    opening: str | None = Field(default=None, max_length=100)
    response_frame: Literal["default", "verified_information", "guide_step", "acknowledge_update"] = "default"


class GroundingSource(StrictModel):
    id: str
    title: str
    provenance: str
    summary: str


class Finding(StrictModel):
    issue_type: str
    intent: str
    evidence: str
    rule_id: str
    urgency_signal: bool = False
    ticket_reference: str | None = None


class AIReport(StrictModel):
    mode: Literal["gemini", "deterministic"]
    model: str | None = None
    status: str
    reply_mode: Literal["gemini_opening", "deterministic_template"] = "deterministic_template"
    language: str = "en"
    findings: list[Finding] = Field(default_factory=list)
    sources: list[GroundingSource] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)


class AgentTurn(StrictModel):
    reservation: str = Field(pattern=r"^(?:local:[1-9]\d*|arbio:rsv-demo-replay-[0-2])$")
    conversation_id: int | None = Field(default=None, gt=0)
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    message: str = Field(min_length=1, max_length=2000)
