
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import DATA_DIR
from ..models import Conversation, Message, Reservation
from ..playbook_schemas import ConversationContext, ReservationContext
from ..schemas import KnowledgeBase, ReservationFixture, StayFixture


class SyntheticStay(BaseModel):
    source: Literal["synthetic_demo"]
    same_unit_as: str
    reservation: ReservationFixture


def demo_fixtures() -> tuple[StayFixture, SyntheticStay]:
    source = StayFixture.model_validate_json((DATA_DIR / "mock-stay.json").read_bytes())
    synthetic = SyntheticStay.model_validate_json(
        (DATA_DIR / "synthetic-demo-stay.json").read_bytes()
    )
    if synthetic.same_unit_as != source.reservation.reference:
        raise ValueError("Synthetic stay must reference the source fixture's unit")
    if synthetic.reservation.reference == source.reservation.reference:
        raise ValueError("Synthetic stay must use a distinct reference")
    return source, synthetic


SOURCE_POLICIES = [
    "Mock FAQ: Paid reservations can view check-in details in the reservation page.",
    "Mock FAQ: Use booking-platform messaging if paid check-in instructions are missing. Access codes are not provided over the phone.",
    "Mock FAQ: Parking is subject to availability and confirmation.",
    "Mock FAQ: Cancellation requests go through the booking platform.",
    "Mock FAQ: A pending payment can be completed from the reservation page.",
    "Mock FAQ: Deposit release depends on damages and outstanding charges.",
    "Mock reservation header shows 11:00 checkout; parts of the wizard use 10:00.",
]


class ContextService:
    def __init__(self):
        self.source, self.synthetic = demo_fixtures()
        self.demo_references = (
            self.source.reservation.reference, self.synthetic.reservation.reference
        )
        knowledge = KnowledgeBase.model_validate_json((DATA_DIR / "knowledge-base.json").read_bytes())
        self.public_faq = {
            item.question: item.answer
            for item in knowledge.entries
            if item.question in {
                "How do I cancel my stay?",
                "How can I get an invoice for my stay?",
            }
        }

    def get(self, session: Session, reservation_id: int) -> ReservationContext | None:
        reservation = session.get(Reservation, reservation_id)
        if reservation is None:
            return None
        unit = reservation.unit
        fixture = None
        provenance = "database"
        if (unit.name, unit.city, unit.country) == (
            self.source.unit.name, self.source.unit.city, self.source.unit.country
        ):
            if reservation.reference == self.demo_references[0]:
                fixture = self.source.reservation
                provenance = "arbio_mock"
            elif reservation.reference == self.demo_references[1]:
                fixture = self.synthetic.reservation
                provenance = "synthetic_demo"

        # Expose only conversation metadata. Message bodies can contain private data.
        conversations = session.execute(
            select(Conversation.id, Conversation.status, func.count(Message.id))
            .outerjoin(Message)
            .where(Conversation.reservation_id == reservation.id)
            .group_by(Conversation.id, Conversation.status)
            .order_by(Conversation.id)
        )
        return ReservationContext(
            reservation_id=reservation.id,
            reference=reservation.reference,
            unit_id=unit.id,
            unit_name=unit.name,
            status=reservation.status,
            check_in=reservation.check_in,
            check_out=reservation.check_out,
            check_in_time=fixture.check_in_time if fixture else None,
            check_out_time=fixture.check_out_time if fixture else None,
            timezone=fixture.timezone if fixture else None,
            provenance=provenance,
            amenities=["Wi-Fi"] if fixture else [],
            source_policies=SOURCE_POLICIES if fixture else [],
            conversations=[
                ConversationContext(id=id_, status=status, message_count=count)
                for id_, status, count in conversations
            ],
        )
