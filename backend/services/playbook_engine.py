
from collections.abc import Collection, Mapping
from pathlib import Path

from ..config import DATA_DIR
from ..playbook_schemas import (
    ActionPlan,
    ActionType,
    EscalationDecision,
    Evidence,
    Playbook,
    PlaybookRule,
    Priority,
    ReservationContext,
    ResolutionDecision,
    Team,
    Trigger,
)


def validate_playbook(data: Mapping) -> Playbook:
    return Playbook.model_validate(data)


def load_playbook(path: Path = DATA_DIR / "playbook.json") -> Playbook:
    return Playbook.model_validate_json(path.read_text(encoding="utf-8"))


class PlaybookEngine:
    def __init__(self, playbook: Playbook):
        self.playbook = playbook
        self._rules = {rule.issue_type: rule for rule in playbook.rules}

    def get_rule(self, issue_type: str) -> PlaybookRule:
        return self._rules.get(issue_type, self._rules["unknown"])

    def list_rules(self) -> list[PlaybookRule]:
        return list(self._rules.values())

    def evaluate_escalation(
        self, issue_type: str, context: ReservationContext, signals: Collection[Trigger] = ()
    ) -> EscalationDecision:
        rule = self.get_rule(issue_type)
        active = {Trigger.ALWAYS, *signals}
        if not context.access_authorized:
            active.add(Trigger.AUTH_UNVERIFIED)
        reasons = sorted(rule.escalation_conditions & active)
        return EscalationDecision(
            required=bool(reasons),
            team=(Team.SAFETY if Trigger.DANGER in reasons else rule.escalation_team)
            if reasons else None,
            reasons=reasons,
        )

    def build_action_plan(
        self, issue_type: str, context: ReservationContext, signals: Collection[Trigger] = ()
    ) -> ActionPlan:
        rule = self.get_rule(issue_type)
        missing = sorted(field for field in rule.required_context if not getattr(context, field))
        escalation = self.evaluate_escalation(issue_type, context, signals)
        action = rule.initial_action
        if escalation.required and action != ActionType.REVIEW:
            action = ActionType.ESCALATE
        elif missing and action != ActionType.REVIEW:
            action = ActionType.CLARIFY
        urgent_danger = Trigger.DANGER in escalation.reasons
        rationale = [f"Matched {rule.name} using proposed demo rule {rule.id}."]
        if escalation.reasons:
            rationale.append("Escalation triggers: " + ", ".join(escalation.reasons))
        if missing:
            rationale.append("Required context is unavailable: " + ", ".join(missing))
        return ActionPlan(
            issue_type=issue_type,
            rule_id=rule.id,
            action=action,
            team=rule.team,
            priority=Priority.URGENT if urgent_danger else rule.priority,
            scope=rule.scope,
            ticket_required=rule.ticket_required,
            human_review_required=(
                rule.human_approval_required or escalation.required or action == ActionType.REVIEW
            ),
            human_approval_required=rule.human_approval_required or urgent_danger,
            rationale=rationale,
            missing_information=missing,
            escalation=escalation,
            resolution_conditions=rule.resolution_conditions,
            guest_response_guidance=rule.guest_response_guidance,
            troubleshooting_steps=rule.troubleshooting_steps
            if action == ActionType.TROUBLESHOOT else [],
        )

    def evaluate_resolution(
        self, issue_type: str, evidence: Collection[Evidence]
    ) -> ResolutionDecision:
        rule = self.get_rule(issue_type)
        missing = [item for item in rule.resolution_conditions if item.evidence not in evidence]
        return ResolutionDecision(ready_for_review=not missing, missing_evidence=missing)
