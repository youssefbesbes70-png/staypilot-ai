
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Conversation, Message, ProcessedRequest, Reservation, utc_now
from ..operations_schemas import ConversationView, ExecutionResult, ProcessRequest, ProcessResult
from .action_executor import execute_message
from .audit_service import record
from .context_service import ContextService
from .guest_workflows import execute_emergency, execute_guest_turn
from .issue_proposals import collect_evidence
from .issue_classifier import classify_issues
from .operations_errors import OperationError
from .operational_priority import assess_guest_work, guest_facts
from .operational_cases import history, link_work, observe_guest
from .playbook_engine import PlaybookEngine


def conversation_for_reservation(
    session: Session, conversation_id: int, reservation_id: int,
) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or conversation.reservation_id != reservation_id:
        raise OperationError("Conversation not found for this reservation", 404)
    return conversation


def view_conversation(session: Session, conversation_id: int, reservation_id: int) -> ConversationView:
    return ConversationView.model_validate(
        conversation_for_reservation(session, conversation_id, reservation_id)
    )


def process(
    session: Session, engine: PlaybookEngine, contexts: ContextService, payload: ProcessRequest, *,
    agent_decision=None, suppress_reply=False, snapshot=None, include_demo=False,
) -> ProcessResult:
    reservation = session.get(Reservation, payload.reservation_id)
    if reservation is None:
        raise OperationError("Reservation not found", 404)
    digest = sha256(payload.model_dump_json(exclude={"request_id"}).encode()).hexdigest()
    previous = session.get(ProcessedRequest, (reservation.id, payload.request_id))
    if previous is not None:
        if previous.payload_hash != digest:
            raise OperationError("Request ID was already used with different input")
        return ProcessResult.model_validate(previous.result)
    if payload.conversation_id is not None:
        conversation = conversation_for_reservation(session, payload.conversation_id, reservation.id)
        if conversation.status != "open":
            raise OperationError("Conversation is not open")
    else:
        conversation = session.scalar(select(Conversation).where(
            Conversation.reservation_id == reservation.id, Conversation.status == "open",
        ).order_by(Conversation.id.desc()).limit(1))
        if conversation is None:
            conversation = Conversation(reservation_id=reservation.id)
            session.add(conversation)
            session.flush()
    conversation.updated_at = utc_now()
    guest = Message(conversation_id=conversation.id, role="guest", body=payload.message)
    session.add(guest)
    session.flush()
    record(session, "guest_message_received", "Stored a guest message for this reservation.",
           actor="guest", conversation_id=conversation.id, reservation_id=reservation.id,
           message_id=guest.id)
    context = contexts.get(session, reservation.id)
    if context is None:
        raise OperationError("Reservation context unavailable", 404)
    held = suppress_reply or conversation.support_mode != "ai"
    safety = execute_emergency(session, engine, reservation, guest, context, contexts,
                               classify_issues(guest.body))
    case_updates = (observe_guest(session, engine, reservation, guest, agent_decision,
                                  checkout_conflict=context.provenance == "arbio_mock",
                                  snapshot=snapshot, include_demo=include_demo)
                    if agent_decision and not safety and agent_decision.report.status != "untrusted_instruction" else {})
    if safety:
        executions, responses = safety
    elif held:
        collect_evidence(session, engine, reservation, guest, context, agent_decision)
        executions, responses = [], []
    elif agent_decision:
        executions, responses = execute_guest_turn(session, engine, reservation, guest, context, contexts, agent_decision)
    else:
        executions, responses = execute_message(session, engine, reservation, guest, context, contexts)
    if not held and not safety:
        relocation = next((event for case in case_updates.values() for event in history(session, case)
                           if event.message_id == guest.id and event.kind == "relocation_requested"), None)
        if relocation:
            executions.insert(0, ExecutionResult(issue_type="payment_dispute", rule_id=engine.get_rule("payment_dispute").id,
                outcome="relocation_review_requested", human_review_required=True, human_approval_required=True))
            text = ("The demo assessment found a synthetic option covering the remaining stay. " if
                    relocation.data.get("synthetic_eligible") else "")
            responses.append(text + "I’ve recorded your request to move. Staff need to confirm availability and suitability, and we’ll need your agreement to a specific offer before any change.")
    if not held and not safety and guest_facts(guest.body).get("infant") and any(
        case.assessment.get("guest_priority") == "urgent" and "no_hot_water" in case.symptoms
        for case in case_updates.values()
    ):
        responses.append("I’ve recorded that you need hot water to care for your baby. Guest assistance for the hot-water issue is now urgent.")
    response = " ".join(responses)
    if agent_decision and not held:
        if not safety and not response.startswith("Leave the area"):
            response = agent_decision.reply(executions, response)
        record(session, "agent_decision", "Validated guest understanding and applied the playbook.",
               conversation_id=conversation.id, mode=agent_decision.report.mode,
               model=agent_decision.report.model, status=agent_decision.report.status,
               reply_mode=agent_decision.report.reply_mode,
               findings=[{"issue": item.issue_type, "intent": item.intent, "rule": item.rule_id}
                         for item in agent_decision.report.findings],
               sources=[source.id for source in agent_decision.report.sources],
               rejected=agent_decision.report.rejected,
               proposed=[item.issue_type for item in agent_decision.report.findings],
               executed=[item.outcome for item in executions])
    if not held and agent_decision and any(item.human_review_required for item in executions):
        if agent_decision and agent_decision.handoff:
            reason = "Guest requested a person"
        elif any(item.ticket and item.ticket.status == "escalated" for item in executions):
            reason = "Escalated issue needs staff review"
        else:
            reason = "Playbook requires staff review"
        queue_handoff(session, conversation, reason)
    assistant = (Message(conversation_id=conversation.id, role="safety" if held else "assistant", body=response)
                 if not held or safety else None)
    if assistant is not None:
        session.add(assistant)
    session.flush()
    tickets = {result.ticket.id: result.ticket for result in executions if result.ticket}
    if agent_decision or safety:
        link_work(session, engine, reservation, guest, case_updates, executions)
    if agent_decision:
        assess_guest_work(session, reservation, guest, {item.issue_type for item in classify_issues(guest.body)}
                          | {item.issue_type for item in executions})
    if safety and held:
        record(session, "emergency_guidance_shown", "Displayed safety guidance and evaluated emergency work during human ownership.",
               reservation_id=reservation.id, conversation_id=conversation.id, message_id=guest.id,
               executed=[item.outcome for item in executions])
    result = ProcessResult(
        conversation_id=conversation.id, reservation_id=reservation.id,
        guest_message_id=guest.id, assistant_message_id=assistant.id if assistant else None, response=response,
        tickets=list(tickets.values()), executions=executions,
        ai=agent_decision.report if agent_decision and not held else None,
    )
    session.add(ProcessedRequest(
        reservation_id=reservation.id, request_id=payload.request_id,
        payload_hash=digest, result=result.model_dump(mode="json"),
    ))
    return result


def queue_handoff(session: Session, conversation: Conversation, reason: str) -> None:
    if conversation.support_mode != "ai":
        return
    conversation.support_mode = "queued"
    conversation.support_reason = reason
    conversation.handoff_at = utc_now()
    record(session, "conversation_queued", "Conversation queued for human support.",
           conversation_id=conversation.id, reason=reason)
