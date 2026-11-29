
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..arbio_schemas import EventResult, IncidentRelationship, ReplayFollowUp, ReplayReview, ReplayState, Snapshot
from ..database import initialize_database, lock_writes, make_engine
from ..import_arbio import BOOTSTRAP, FRONT_KNOWLEDGE, FRONT_NOTICE, FRONT_SYSTEM
from ..models import (AuditEvent, Conversation, DeploymentState, Incident, IncidentReservation, Message,
                      Reservation, Ticket, Unit, operation_time)
from ..operations_migration import migrate_operations
from ..operations_schemas import ProcessRequest
from .action_executor import execute_message
from .arbio_context import ArbioContext, ArbioPlaybook, ticket_view
from .audit_service import record
from .conversation_service import process
from .incident_service import TERMINAL
from .operations_errors import OperationError


HEAT = {"heating_failure", "no_hot_water"}
ACTION_LABELS = {
    "visit_front_building": "Simulate site visit",
    "call_building_management": "Simulate contacting building management",
    "refer_keybox": "Simulate authorized fallback referral",
    "confirm_entry": "Confirm simulated guest entry",
    "call_vendor": "Simulate contacting unit technician",
    "contact_owner": "Simulate contacting owner",
    "confirm_visit": "Confirm simulated technician attendance",
    "ask_owner_about_repair": "Simulate asking owner about repair",
}
REVIEWS = {
    "S01-02": ("Technician surcharge", "The technician offered a paid afternoon slot or a weekday slot.",
               "Property Management", ["Request spending approval", "Review the weekday slot"],
               "Confirm who can approve the surcharge and keep the guest informed."),
    "S01-03": ("Owner unavailable", "The owner is unavailable until Monday.",
               "Property Management", ["Escalate to duty coverage", "Assess temporary accommodation"],
               "Ask duty Property Management to review safe alternatives."),
    "S01-04": ("Relocation request", "The guest asked to move to a hotel.",
               "Central Ops and Property Management", ["Verify actual availability", "Review support for the current stay"],
               "Check options and obtain authorization before confirming a move."),
    "S01-06": ("Refund or relocation review", "The guest requested a refund or another place to stay.",
               "Guest Experience and Central Ops", ["Assess compensation", "Verify relocation options"],
               "Review both options and keep the unresolved repair open."),
    "S01-07": ("Boiler repair approval", "The owner requested a discussion before approving the repair.",
               "Property Management", ["Follow up with the owner", "Review safe guest alternatives"],
               "Continue guest support while approval remains pending."),
    "S02-01": ("Preventive lock maintenance", "The apartment lock reported a critical 5% battery before arrival.",
               "Property Management", ["Review replacement with the local team", "Verify authorized fallback coverage"],
               "Prioritize the scheduled arrival and prepare a verified backup procedure."),
}


def utc_naive(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(tzinfo=None)


class ReplayRun:
    def __init__(self, folder: Path, snapshot: Snapshot, engine, scenarios: list[str], run_id: str):
        self.id = run_id
        self.path = folder / (uuid4().hex + ".db")
        self.snapshot = snapshot
        self.contexts = ArbioContext(snapshot)
        self.engine = ArbioPlaybook(engine.playbook, snapshot)
        self.scenarios = sorted(set(scenarios))
        indexed = {scenario.id: scenario for scenario in snapshot.scenarios}
        if any(id_ not in indexed or not indexed[id_].supported for id_ in self.scenarios):
            raise OperationError("Unsupported replay scenario", 422)
        self.events = sorted((event for id_ in self.scenarios for event in indexed[id_].events),
                             key=lambda event: (event.at, event.id))
        self.at = snapshot.at
        self.outcomes: list[EventResult] = []
        self.actions: set[str] = set()
        self.db = make_engine(self.path)
        try:
            initialize_database(self.db)
            migrate_operations(self.db)
            self._seed(indexed)
        except BaseException:
            self.dispose()
            raise

    def dispose(self):
        self.db.dispose()
        self.path.unlink(missing_ok=True)

    def _seed(self, indexed):
        with Session(self.db) as session, session.begin():
            units = {}
            stays = {}
            conversations = {}
            for unit in self.snapshot.units:
                row = Unit(name=unit.name, city=unit.city, country=unit.country,
                           created_at=utc_naive(self.at), updated_at=utc_naive(self.at))
                units[unit.id] = row
                session.add(row)
            session.flush()
            self.unit_ids = {row.id: source_id for source_id, row in units.items()}
            for stay in self.snapshot.reservations:
                row = Reservation(unit=units[stay.unit_id], reference=stay.id,
                    status=stay.lifecycle, check_in=stay.arrival, check_out=stay.departure,
                    guest_count=stay.guests, created_at=utc_naive(stay.created_at),
                    updated_at=utc_naive(self.at))
                stays[stay.id] = row
                session.add(row)
            session.flush()
            self.reservation_ids = {source_id: row.id for source_id, row in stays.items()}
            self.stay_refs = {row.id: source_id for source_id, row in stays.items()}
            excerpts = {}
            for conversation in self.snapshot.conversations:
                stay = stays[conversation.reservation_id]
                row = Conversation(reservation_id=stay.id,
                    status="closed" if stay.status in {"cancelled", "completed"} else "open",
                    created_at=utc_naive(min(message.at for message in conversation.messages)),
                    updated_at=utc_naive(conversation.latest_activity_at))
                session.add(row)
                session.flush()
                conversations[conversation.reservation_id] = row.id
                for message in sorted(conversation.messages, key=lambda message: (message.at, message.id)):
                    historical = Message(conversation_id=row.id, role=message.role,
                        body=message.excerpt or "[Historical content withheld in demo]",
                        created_at=utc_naive(message.at))
                    session.add(historical)
                    if message.excerpt and message.role == "guest":
                        excerpts[message.id] = (stay.id, historical, message.at)
            session.flush()
            self.conversation_ids = conversations

            # Only reviewed still-open complaints are processed at snapshot time.
            # The imported message is reused to avoid duplicating source history.
            for id_ in self.scenarios:
                for source_id in BOOTSTRAP.get(id_, ()):
                    reservation_id, historical, reported_at = excerpts[source_id]
                    reservation = session.get(Reservation, reservation_id)
                    token = operation_time.set(self.at)
                    try:
                        executions, replies = execute_message(
                            session, self.engine, reservation, historical,
                            self.contexts.get(session, reservation_id), self.contexts,
                        )
                        for result in executions:
                            if result.ticket:
                                ticket = session.get(Ticket, result.ticket.id)
                                ticket.created_at = utc_naive(reported_at)
                                if ticket.incident_id is not None:
                                    incident = session.get(Incident, ticket.incident_id)
                                    incident.first_reported_at = utc_naive(reported_at)
                        record(session, "snapshot_triage",
                            "Triaged a reviewed historical complaint. Response is a local recommendation.",
                            conversation_id=historical.conversation_id, source_message_id=source_id,
                            recommended_response=" ".join(replies))
                    finally:
                        operation_time.reset(token)
            token = operation_time.set(self.at)
            try:
                session.flush()
                self._record_building_links(session, self.at, self.outcomes)
                if "S01" in self.scenarios:
                    record(session, "incident_kept_separate",
                        "The rear-building apartment has an independent boiler and is outside the shared front-building system.",
                        source=FRONT_KNOWLEDGE, unit_id=indexed["S01"].unit_ids[0])
                session.flush()
            finally:
                operation_time.reset(token)

    def available_actions(self):
        applied = {outcome.event_id for outcome in self.outcomes if outcome.status == "applied"}
        remaining = {event.prerequisite for event in self.events[len(self.outcomes):]}
        allowed = {
            "visit_front_building": True,
            "call_building_management": True,
            "refer_keybox": "S02-06" in applied,
            "confirm_entry": "S02-09" in applied and "refer_keybox" in self.actions,
            "call_vendor": True,
            "contact_owner": True,
            "confirm_visit": "S01-02" in applied,
            "ask_owner_about_repair": "contact_owner" in self.actions,
        }
        return [action for action, eligible in allowed.items()
                if eligible and action in remaining and action not in self.actions]

    def add_action(self, action: str):
        if action not in self.available_actions():
            raise OperationError("Simulated action is unavailable at this point")
        token = operation_time.set(self.at)
        try:
            with Session(self.db) as session, session.begin():
                record(session, "replay_action", ACTION_LABELS[action] + ". No external action occurred.",
                       actor="operator", replay_run=self.id, action=action)
                if action == "confirm_entry":
                    stay_id = next(row.reservation_ids[0] for row in self.snapshot.scenarios if row.id == "S02")
                    for ticket in session.scalars(select(Ticket).where(
                        Ticket.reservation_id == self.reservation_ids[stay_id],
                        Ticket.issue_type == "unable_to_enter", Ticket.status.not_in(TERMINAL),
                    )):
                        ticket.next_action = "Confirm guest update and arrange backup-key recovery before closure."
                        record(session, "replay_work_update", ticket.next_action, ticket_id=ticket.id,
                               source="StayPilot public demonstration policy")
        finally:
            operation_time.reset(token)
        self.actions.add(action)

    def advance(self, expected_event: str | None = None):
        if expected_event and any(row.event_id == expected_event for row in self.outcomes):
            return
        if len(self.outcomes) == len(self.events):
            raise OperationError("There are no remaining events")
        event = self.events[len(self.outcomes)]
        if expected_event and expected_event != event.id:
            raise OperationError("That event is not next in this replay")
        status = "applied"
        explanation = "Recorded the source observation in the isolated replay."
        response = None
        token = operation_time.set(event.at)
        try:
            with Session(self.db) as session, session.begin():
                session.execute(text("BEGIN IMMEDIATE"))
                if event.conditional and (not event.prerequisite or event.prerequisite not in self.actions):
                    status = "blocked"
                    explanation = "Prerequisite not met: " + ACTION_LABELS.get(event.prerequisite, "review required")
                elif event.kind == "arrival":
                    status = "skipped"
                    explanation = "Arrival is informational and supplies neither confirmed entry nor heating evidence."
                elif event.kind == "guest_message":
                    if event.reservation_id is None or event.summary is None:
                        status, explanation = "skipped", "Guest message lacks a reviewed binding."
                    else:
                        result = process(session, self.engine, self.contexts, ProcessRequest(
                            reservation_id=self.reservation_ids[event.reservation_id],
                            conversation_id=self.conversation_ids.get(event.reservation_id),
                            request_id=f"replay-{self.id}-{event.id}", message=event.summary,
                        ))
                        response = result.response
                        explanation = "Processed the reviewed guest message through the real conversation engine."
                        if event.id in {"S01-04", "S01-06"}:
                            response = ("Iâ€™ve flagged your request for a move. Our team needs to check actual availability "
                                        "and approve any change. Weâ€™ll keep the heating issue open.")
                            if event.id == "S01-06":
                                response += " Guest Experience also needs to review your refund request."
                            session.get(Message, result.assistant_message_id).body = response
                        if event.id == "S02-10":
                            response += " Iâ€™ve recorded that you got inside. Staff still need to verify the access setup."
                            session.get(Message, result.assistant_message_id).body = response
                        if event.id == "S02-09" and "refer_keybox" in self.actions:
                            response = ("The authorized backup key box referral is recorded. Follow Guest Communicationâ€™s verified instructions "
                                        "and confirm whether you can get inside. Keep the access request open until entry is confirmed.")
                            session.get(Message, result.assistant_message_id).body = response
                        for ticket in result.tickets:
                            record(session, "replay_guest_response", "Stored a simulated guest response in the conversation.",
                                ticket_id=ticket.id, conversation_id=result.conversation_id, event_id=event.id)
                elif event.id in {"S04-02", "S04-04", "S01-02", "S01-03", "S01-05", "S01-07", "S02-07"}:
                    source = next(row for row in self.snapshot.scenarios if row.id == event.id[:3])
                    ids = [self.reservation_ids[id_] for id_ in source.reservation_ids]
                    tickets = session.scalars(select(Ticket).where(
                        Ticket.status.not_in(TERMINAL),
                        (Ticket.reservation_id.in_(ids)) | Ticket.incident_id.in_(select(
                            IncidentReservation.incident_id
                        ).where(IncidentReservation.reservation_id.in_(ids))),
                    ))
                    next_action = {
                        "S04-02": "Coordinate with building management; verify the repair plan.",
                        "S04-04": "Duty Property Management to review the emergency handoff.",
                        "S01-02": "Review offered vendor slots and any required budget approval.",
                        "S01-03": "Owner approval remains pending. Review safe alternatives with Property Management.",
                        "S01-05": "Review part availability and safe alternatives with Property Management.",
                        "S01-07": "Property Management to review the owner's request to discuss the repair.",
                        "S02-07": "Guest Communication night queue to confirm a safe access fallback.",
                    }[event.id]
                    for ticket in tickets:
                        if (event.id.startswith(("S01", "S04")) and ticket.issue_type not in HEAT
                            or event.id.startswith("S02") and ticket.issue_type != "unable_to_enter"):
                            continue
                        ticket.next_action = next_action
                        record(session, "replay_work_update", next_action,
                            ticket_id=ticket.id, incident_id=ticket.incident_id, source=event.id)
                    explanation = "Applied an operational observation to the next action on affected active work."
                outcome = EventResult(event_id=event.id, at=event.at, status=status,
                                      explanation=explanation, response=response)
                record(session, "replay_event", explanation, replay_run=self.id,
                       event_id=event.id, outcome=status, prerequisite=event.prerequisite,
                       observation=event.summary if status == "applied" else None)
                self._record_building_links(session, event.at, [*self.outcomes, outcome])
                self._record_follow_ups(session, event.at, [*self.outcomes, outcome])
        finally:
            operation_time.reset(token)
        self.outcomes.append(outcome)
        self.at = event.at

    def _building(self, session, at, outcomes, unit_rows):
        notice = next((row for row in self.snapshot.notices if row.id == FRONT_NOTICE), None)
        if not notice or not notice.building_id or not notice.effective_from or not notice.estimated_end:
            return None, set()
        continued = any(row.event_id == "S04-03" and row.status == "applied" for row in outcomes)
        end = notice.estimated_end + (timedelta(hours=12) if continued else timedelta())
        mapped_units = {row.id for row in self.snapshot.units
                        if row.building_id == notice.building_id and row.shared_system == FRONT_SYSTEM}
        matches = [
            row for row in unit_rows if row.unit_ids[0] in mapped_units
            and session.get(Incident, int(row.id.split("-")[1])).issue_type in HEAT
            and row.status not in TERMINAL
            and notice.effective_from <= session.get(Incident, int(row.id.split("-")[1])).first_reported_at.replace(tzinfo=UTC) <= end
        ]
        if not matches:
            return None, set()
        confirmed = {id_ for row in matches for id_ in row.confirmed_reservations}
        potential = set()
        for stay in self.snapshot.reservations:
            if stay.unit_id not in mapped_units or stay.lifecycle not in {"during_stay", "pre_checkin", "confirmed"}:
                continue
            arrival = datetime.combine(stay.arrival, stay.check_in, self.snapshot.at.tzinfo)
            departure = datetime.combine(stay.departure, stay.check_out, self.snapshot.at.tzinfo)
            if arrival <= end and departure > max(at, notice.effective_from) and stay.id not in confirmed:
                potential.add(stay.id)
        evidence = [f"Operational email {notice.id}: dated front-building central heating and hot-water work.",
                    f"Knowledge {FRONT_KNOWLEDGE}: shared front-building system; rear units have independent boilers."]
        if continued:
            evidence.append("S04-03: post-estimate guest report supports tracking ongoing impact; restoration remains unverified.")
        return IncidentRelationship(
            id=f"building-{notice.building_id}-central-heat", scope="building",
            title="Juniper Court front building Â· central heating and hot water",
            status="open", unit_ids=sorted({row.unit_ids[0] for row in matches}),
            building_id=notice.building_id,
            confirmed_reservations=sorted(confirmed), potentially_affected_reservations=sorted(potential),
            ticket_ids=sorted({id_ for row in matches for id_ in row.ticket_ids}), evidence=evidence,
            explanation="Coordinated by shared infrastructure and a dated matching notice. Unit cases retain their own evidence and ownership.",
            coordination_targets=["Guest updates at least every 30 minutes",
                                  "Retry building management after 15 minutes without a response or plan",
                                  "Duty Property Management reviews spending or relocation at 60 minutes without a plan"],
        ), {row.id for row in matches}

    def _relationships(self, session, at, outcomes):
        tickets = list(session.scalars(select(Ticket).order_by(Ticket.id)))
        links = {}
        for link in session.scalars(select(IncidentReservation)):
            links.setdefault(link.incident_id, []).append(self.stay_refs[link.reservation_id])
        units = [IncidentRelationship(
            id=f"unit-{row.id}", scope="unit", title=row.title, status=row.status,
            unit_ids=[self.unit_ids[row.unit_id]], confirmed_reservations=sorted(links.get(row.id, [])),
            ticket_ids=[ticket.id for ticket in tickets if ticket.incident_id == row.id],
            explanation=("Independent unit infrastructure; no verified shared cause." if
                         self.contexts.units[self.unit_ids[row.unit_id]].shared_system is None
                         else "Unit work item retained for this symptom and its verified reports."),
        ) for row in session.scalars(select(Incident).order_by(Incident.id))]
        building, linked = self._building(session, at, outcomes, units)
        if building:
            for row in units:
                if row.id in linked:
                    row.parent_id = building.id
        reservations = [
            IncidentRelationship(
                id=f"reservation-{ticket.id}", scope="reservation", title=ticket.title, status=ticket.status,
                unit_ids=[self.unit_ids[ticket.unit_id]], confirmed_reservations=[self.stay_refs[ticket.reservation_id]],
                ticket_ids=[ticket.id], explanation="Reservation-specific work; excluded from shared-system correlation.",
            ) for ticket in tickets if ticket.reservation_id is not None
        ]
        return tickets, ([building] if building else []) + units + reservations

    def _record_building_links(self, session, at, outcomes):
        _, groups = self._relationships(session, at, outcomes)
        prior = {row.details.get("child") for row in session.scalars(select(AuditEvent).where(
            AuditEvent.event_type == "building_incident_linked"
        ))}
        for row in groups:
            if row.parent_id and row.id not in prior:
                record(session, "building_incident_linked",
                    "Linked active unit issue using same shared system, matching symptoms and time-scoped maintenance evidence.",
                    child=row.id, parent=row.parent_id, source=FRONT_NOTICE)
                for ticket_id in row.ticket_ids:
                    ticket = session.get(Ticket, ticket_id)
                    ticket.next_action = "Coordinate with building management and keep the guest informed."

    def _record_follow_ups(self, session, at, outcomes):
        _, groups = self._relationships(session, at, outcomes)
        building = next((item for item in groups if item.scope == "building"), None)
        if building is None:
            return
        session.flush()
        contact = session.scalar(select(AuditEvent.created_at).where(
            AuditEvent.event_type == "replay_action",
            AuditEvent.details["action"].as_string() == "call_building_management",
        ))
        last_response = session.scalar(select(AuditEvent.created_at).where(
            AuditEvent.event_type == "replay_guest_response", AuditEvent.ticket_id.in_(building.ticket_ids)
        ).order_by(AuditEvent.created_at.desc()).limit(1))
        anchor = last_response or utc_naive(self.snapshot.at)
        candidates = [("guest_update", anchor, 30, "Prepare a guest update with the known status and next review time.")]
        if contact is not None:
            candidates += [
                ("retry_management", contact, 15, "Retry building management if no repair plan has been confirmed."),
                ("duty_review", contact, 60, "Ask duty Property Management to review spending or relocation options."),
            ]
        previous = set(session.scalars(select(AuditEvent.details["key"].as_string()).where(
            AuditEvent.event_type == "replay_deadline_follow_up"
        )))
        for kind, start, minutes, action in candidates:
            due = start.replace(tzinfo=UTC) + timedelta(minutes=minutes)
            key = f"{building.id}/{kind}/{start.isoformat()}"
            if at >= due and key not in previous:
                record(session, "replay_deadline_follow_up", action, key=key,
                       relationship_id=building.id, due_at=due.isoformat(), source="StayPilot public demonstration policy")

    def state(self):
        with Session(self.db) as session:
            tickets, groups = self._relationships(session, self.at, self.outcomes)
            shared_tickets = {id_ for row in groups if row.scope == "building" for id_ in row.ticket_ids}
            first_responses = {}
            for row in session.scalars(select(AuditEvent).where(
                AuditEvent.event_type == "replay_guest_response"
            ).order_by(AuditEvent.id)):
                first_responses.setdefault(row.ticket_id, row.created_at.replace(tzinfo=UTC))
            return ReplayState(
                run_id=self.id, scenarios=self.scenarios, simulated_at=self.at,
                next_event=self.events[len(self.outcomes)] if len(self.outcomes) < len(self.events) else None,
                available_actions=self.available_actions(), events=self.events, outcomes=self.outcomes,
                tickets=[ticket_view(ticket, self.engine, current=self.at,
                    first_response=first_responses.get(ticket.id), is_building_work=ticket.id in shared_tickets)
                    for ticket in tickets], incidents=groups,
                decisions=[row.details["explanation"] for row in session.scalars(select(AuditEvent).where(
                    AuditEvent.event_type.in_(["building_incident_linked", "incident_kept_separate"])
                ).order_by(AuditEvent.id))],
                completed_actions=sorted(self.actions),
                follow_ups=[ReplayFollowUp(incident_id=details["relationship_id"], due_at=details["due_at"],
                    action=details["explanation"]) for details in session.scalars(select(AuditEvent.details).where(
                        AuditEvent.event_type == "replay_deadline_follow_up").order_by(AuditEvent.id))],
                reviews=[ReplayReview(source_event=outcome.event_id, title=review[0], reason=review[1],
                    owner=review[2], options=review[3], next_action=review[4],
                    status="blocked" if outcome.event_id == "S01-03" else "pending")
                    for outcome in self.outcomes if outcome.status == "applied"
                    and (review := REVIEWS.get(outcome.event_id)) is not None],
            )


class ScenarioLab:
    def __init__(self, folder: Path, snapshot: Snapshot | None, engine):
        self.folder = folder
        self.snapshot = snapshot
        self.engine = engine
        self.runs = {}
        self.lock = RLock()

    def start(self, scenarios):
        with self.lock:
            if self.snapshot is None:
                raise OperationError("Import the official dataset first", 409)
            if len(self.runs) >= 12:
                raise OperationError("Scenario Lab has reached its local run limit; restart to clear inactive demos")
            run = ReplayRun(self.folder, self.snapshot, self.engine, scenarios, uuid4().hex)
            self.runs[run.id] = run
            return run.state()

    def operation(self, run_id, kind, action=None):
        with self.lock:
            run = self.runs.get(run_id)
            if run is None:
                raise OperationError("Replay run not found", 404)
            if kind == "next":
                run.advance(action)
            elif kind == "action":
                run.add_action(action)
            elif kind == "reset":
                replacement = ReplayRun(self.folder, self.snapshot, self.engine, run.scenarios, run.id)
                run.dispose()
                self.runs[run_id] = run = replacement
            return run.state()

    def close(self):
        for run in self.runs.values():
            run.dispose()


class DurableScenarioLab(ScenarioLab):
    """Store ordered replay commands in PostgreSQL and reconstruct temporary state per request."""

    def __init__(self, folder, snapshot, engine, sessions):
        super().__init__(folder, snapshot, engine)
        self.sessions = sessions

    def start(self, scenarios):
        if self.snapshot is None:
            raise OperationError("Synthetic replay is unavailable", 409)
        run_id = uuid4().hex
        with self.sessions.begin() as session:
            lock_writes(session)
            runs = list(session.scalars(select(DeploymentState).where(DeploymentState.key.like("replay:%"))))
            now = int(datetime.now(UTC).timestamp())
            active = [row for row in runs if row.value["until"] > now]
            if len(active) >= 12:
                raise OperationError("The daily demo replay capacity has been reached", 409)
            for row in runs:
                if row.value["until"] <= now:
                    session.delete(row)
            value = {"scenarios": scenarios, "commands": [], "digest": self.snapshot.digest, "until": now + 86400}
            initial = self._reconstruct(run_id, value, "state", None)[0]
            session.add(DeploymentState(key=f"replay:{run_id}", value=value))
            return initial

    def _reconstruct(self, run_id, value, kind, action):
        # The request owns its SQLite materialization. Concurrent reads never share a path.
        from tempfile import TemporaryDirectory

        with TemporaryDirectory(dir=self.folder, prefix="run-") as folder:
            run = ReplayRun(Path(folder), self.snapshot, self.engine, value["scenarios"], run_id)
            try:
                commands = [] if kind == "reset" else list(value["commands"])
                for past_kind, past_action in commands:
                    if past_kind == "next":
                        run.advance(past_action)
                    else:
                        run.add_action(past_action)
                if kind == "next":
                    before = len(run.outcomes)
                    run.advance(action)
                    if len(run.outcomes) != before:
                        commands.append(["next", run.outcomes[-1].event_id])
                elif kind == "action":
                    run.add_action(action)
                    commands.append(["action", action])
                return run.state(), commands
            finally:
                run.dispose()

    def operation(self, run_id, kind, action=None):
        with self.sessions.begin() as session:
            if kind != "state":
                lock_writes(session)
            row = session.get(DeploymentState, f"replay:{run_id}")
            if row is None or row.value["until"] <= int(datetime.now(UTC).timestamp()):
                raise OperationError("Replay run not found or expired", 404)
            if self.snapshot is None or row.value["digest"] != self.snapshot.digest:
                raise OperationError("Replay fixture changed. Start a new run.", 409)
            state, commands = self._reconstruct(run_id, row.value, kind, action)
            if kind != "state":
                row.value = {**row.value, "commands": commands}
            return state
