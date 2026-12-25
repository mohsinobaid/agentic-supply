"""Typed records for every scenario source. Rows that fail validation are rejected, never coerced into guesses."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


def _utc(v: datetime) -> datetime:
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(_utc)]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return None if v == "" else v


class Order(Record):
    order_id: str
    customer: str
    site: str
    product: str
    qty: int = Field(gt=0)
    priority: int = Field(ge=1)
    due_at: UtcDatetime


class BomLine(Record):
    product: str
    part: str
    qty_per_unit: int = Field(gt=0)


class InventoryRecord(Record):
    record_id: str
    site: str
    part: str
    on_hand: int = Field(ge=0)
    safety_stock: int = Field(ge=0)


class Shipment(Record):
    shipment_id: str
    supplier_id: str
    part: str
    dest_site: str
    qty: int = Field(gt=0)
    original_eta: UtcDatetime
    revised_eta: UtcDatetime | None = None
    status: Literal["IN_TRANSIT", "DELAYED", "DELIVERED", "CANCELLED"]

    @property
    def effective_eta(self) -> datetime:
        return self.revised_eta or self.original_eta


class CapacityRecord(Record):
    record_id: str
    site: str
    date: date
    capacity_units: int = Field(ge=0)
    note: str | None = None


class Supplier(Record):
    supplier_id: str
    name: str
    part: str
    role: Literal["PRIMARY", "ALTERNATE"]
    unit_cost: float = Field(ge=0)
    lead_time_hours: float = Field(ge=0)
    min_order_qty: int = Field(ge=0)


class Lane(Record):
    lane_id: str
    from_site: str
    to_site: str
    transit_hours: float = Field(ge=0)
    cost_per_unit: float = Field(ge=0)
    fg_cost_per_unit: float = Field(ge=0)


class Policy(BaseModel):
    horizon_hours: float = Field(gt=0)
    production_lead_hours: float = Field(ge=0)
    expedite_budget: float = Field(ge=0)
    currency: str = "USD"


class ScenarioMeta(BaseModel):
    scenario_id: str
    description: str = ""
    as_of: UtcDatetime
    policy: Policy
    faults: dict[str, str] = Field(default_factory=dict)
