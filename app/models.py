from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool


PositiveID = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookingRequest(Contract):
    hold_seconds: Annotated[int, Field(strict=True, ge=5, le=900)] = 120


class SensorReading(Contract):
    lot_id: PositiveID
    spot_id: PositiveID
    event_id: UUID
    # Remain within JavaScript's exact-integer range on the dashboard.
    sequence: Annotated[int, Field(strict=True, ge=1, le=9007199254740991)]
    occupied: StrictBool
    observed_at: AwareDatetime


class SensorEvent(SensorReading):
    version: Literal[1]
    type: Literal["sensor.reading"]


class ActivityEvent(Contract):
    version: Literal[1]
    type: Literal["reservation.created", "reservation.cancelled", "reservation.expired", "sensor.applied"]
    event_id: UUID
    lot_id: PositiveID
    spot_id: PositiveID
    occurred_at: AwareDatetime
    data: dict
