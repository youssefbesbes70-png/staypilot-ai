from datetime import date, time
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class UnitFixture(BaseModel):
    name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    country: str = Field(min_length=1)


class ReservationFixture(BaseModel):
    reference: str = Field(min_length=1)
    check_in: date
    check_out: date
    check_in_time: time
    check_out_time: time
    guest_count: int = Field(gt=0)
    timezone: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_stay_dates(self):
        if self.check_out <= self.check_in:
            raise ValueError("Check-out must be after check-in")
        return self


class StayFixture(BaseModel):
    source: Literal["synthetic_public_demo"]
    unit: UnitFixture
    reservation: ReservationFixture


class FAQEntry(BaseModel):
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)


class KnowledgeBase(BaseModel):
    source: Literal["synthetic_public_demo"]
    entries: list[FAQEntry] = Field(min_length=1)
