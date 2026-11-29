
from datetime import UTC, datetime, time, timedelta, timezone

from ..arbio_schemas import ReplayTicket, Snapshot
from ..models import Ticket
from ..operations_schemas import TicketView
from ..playbook_schemas import ActionType, Priority, Team
from .context_service import ContextService
from .playbook_engine import PlaybookEngine


class ArbioContext(ContextService):
    def __init__(self, snapshot: Snapshot):
        super().__init__()
        self.snapshot = snapshot
        self.stays = {stay.id: stay for stay in snapshot.reservations}
        self.units = {unit.id: unit for unit in snapshot.units}

    def get(self, session, reservation_id):
        context = super().get(session, reservation_id)
        if context is None or context.reference not in self.stays:
            return context
        stay = self.stays[context.reference]
        unit = self.units[stay.unit_id]
        return context.model_copy(update={
            "provenance": "arbio_bbh_2026", "check_in_time": stay.check_in,
            "check_out_time": stay.check_out, "timezone": self.snapshot.timezone,
            "amenities": (["Wi-Fi"] if unit.wifi_available else []) + [
                item.name for item in unit.equipment if item.status == "operational"
            ],
            "source_policies": ["StayPilot public demonstration policy"],
        })


class ArbioPlaybook(PlaybookEngine):
    def __init__(self, playbook, snapshot: Snapshot):
        super().__init__(playbook)
        self.countries = {unit.name: unit.country for unit in snapshot.units}

    def build_action_plan(self, issue_type, context, signals=()):
        plan = super().build_action_plan(issue_type, context, signals)
        rule = self.get_rule(issue_type)
        vienna = self.countries.get(context.unit_name) == "AT"
        pm = Team.ARBIO_PM_AT if vienna else Team.ARBIO_PM_DE
        cleaner = Team.ARBIO_CLEAN_AT if vienna else Team.ARBIO_CLEAN_DE
        work = {
            Team.SUPPORT: Team.ARBIO_GUEST, Team.MAINTENANCE: pm, Team.SAFETY: pm,
            Team.HOUSEKEEPING: cleaner, Team.BILLING: Team.ARBIO_EXPERIENCE,
        }[plan.team]
        if plan.escalation.required:
            target = Team.ARBIO_EXPERIENCE if issue_type == "payment_dispute" else pm
            plan.escalation.team = target
        if plan.action == ActionType.TROUBLESHOOT:
            plan.troubleshooting_steps = []
            plan.guest_response_guidance = (
                "I can help verify the unit's Wi-Fi setup through the authorized support channel. "
                "Please tell me whether more than one device is affected."
            )
        plan.team = work
        plan.rationale.append(rule.provenance.documented_reference or "Arbio BBH 2026 · proposed routing")
        return plan


def ticket_view(
    ticket: Ticket, engine: PlaybookEngine, *, current: datetime,
    first_response: datetime | None, is_building_work: bool,
) -> ReplayTicket:
    start = ticket.created_at.replace(tzinfo=UTC)
    local = start.astimezone(timezone(timedelta(hours=1)))
    if is_building_work:
        target, due = "First guest response within 5 minutes (§11)", start + timedelta(minutes=5)
    elif ticket.priority == Priority.URGENT:
        target, due = "Immediate guest response", start
    elif ticket.priority == Priority.HIGH:
        target, due = "Guest response within 2 hours", start + timedelta(hours=2)
    else:
        # Normal is mapped to Medium in the demo. No official shift-end deadline exists.
        target = "Same working day · demo uses the local day for active coverage"
        due = datetime.combine(local.date(), time(23, 59, 59), local.tzinfo)
    rule = engine.get_rule(ticket.issue_type or "unknown")
    return ReplayTicket(
        **TicketView.model_validate(ticket).model_dump(),
        guest_owner=Team.ARBIO_GUEST,
        coordinator=(
            ticket.assigned_team if ticket.assigned_team in {Team.ARBIO_PM_AT, Team.ARBIO_PM_DE}
            else Team.ARBIO_GUEST
        ),
        work_team="building_management" if is_building_work else ticket.assigned_team or Team.ARBIO_GUEST,
        external_partner=("Building management" if is_building_work else
                          "Local technician · assignment pending" if ticket.assigned_team in {Team.ARBIO_PM_AT, Team.ARBIO_PM_DE}
                          else None),
        response_due_at=due,
        response_target=target,
        repair_target="Urgent unit repair job target: next day (§7)"
        if ticket.priority == Priority.URGENT and ticket.assigned_team in {Team.ARBIO_PM_DE, Team.ARBIO_PM_AT}
        and not is_building_work else None,
        source_reference=rule.provenance.documented_reference or "Arbio BBH 2026 · proposed routing",
        first_response_at=first_response,
        response_status=("met" if first_response <= due else "late") if first_response
        else ("overdue" if current > due else "pending"),
    )
