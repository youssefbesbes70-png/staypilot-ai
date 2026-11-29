
from sqlalchemy.orm import Session

from ..models import AuditEvent


def record(
    session: Session, event_type: str, explanation: str, *,
    actor: str = "system", ticket_id: int | None = None,
    conversation_id: int | None = None, incident_id: int | None = None,
    reservation_id: int | None = None, **metadata,
) -> None:
    details = {"explanation": explanation, **metadata}
    if incident_id is not None:
        details["incident_id"] = incident_id
    if reservation_id is not None:
        details["reservation_id"] = reservation_id
    session.add(AuditEvent(
        actor=actor, event_type=event_type, ticket_id=ticket_id,
        conversation_id=conversation_id, details=details,
    ))
