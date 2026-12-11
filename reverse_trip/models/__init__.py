from datetime import date
from decimal import Decimal
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(Model):
    provider: str
    tool: str
    retrieved_at: AwareDatetime
    service_date: date | None = None
    record_id: str | None = None
    url: str | None = None
    field: str | None = None


T = TypeVar("T")


class ToolResult(Model, Generic[T]):
    status: Literal["ok", "partial", "empty", "unavailable"]
    data: T | None = None
    source: Source | None = None
    deep_link: str | None = None
    link_kind: Literal["native", "search_fallback"] | None = None
    issues: tuple[str, ...] = ()


class Money(Model):
    low: Decimal = Field(ge=0, allow_inf_nan=False)
    high: Decimal = Field(ge=0, allow_inf_nan=False)
    currency: Literal["CNY"] = "CNY"
    basis: Literal["fare", "estimate", "free"] = "fare"
    note: str | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.low > self.high:
            raise ValueError("费用上限须大于或等于下限")
        return self


class AccumulatedCost(Model):
    known_low: Decimal = Decimal(0)
    known_high: Decimal = Decimal(0)
    currency: Literal["CNY"] = "CNY"
    unverified_node_ids: tuple[str, ...] = ()


Coordinates = tuple[Annotated[float, Field(ge=-180, le=180)], Annotated[float, Field(ge=-90, le=90)]]


class PlaceHint(Model):
    text: str = Field(min_length=1)
    city: str | None = None
    exact: bool = False
    match_id: str | None = None
    coordinates: Coordinates | None = None


class Place(Model):
    id: str
    name: str
    city: str
    city_code: str
    district: str | None = None
    address: str | None = None
    coordinates: str
    timezone: str
    precision: Literal["exact", "area_estimate"] = "area_estimate"
    source: Source


class PlaceChoice(Model):
    field: Literal["origin", "destination", "departure_hub", "arrival_hub"]
    query: str
    city: str | None = None
    candidates: tuple[Place, ...]


class Transport(Model):
    allowed_modes: tuple[str, ...] = ()
    preferred_modes: tuple[str, ...] = ()
    allow_fallback: bool = True
    high_speed_only: bool = False


class HotelVisit(Model):
    purpose: Literal["visit", "drop_bags", "early_checkin"] = "visit"
    hotel: PlaceHint | None = None
    checkin_date: date | None = None
    checkout_date: date | None = None

    @model_validator(mode="after")
    def stay_dates(self):
        if self.checkin_date and self.checkout_date and self.checkout_date <= self.checkin_date:
            raise ValueError("退房日期必须晚于入住日期")
        if bool(self.checkin_date) != bool(self.checkout_date):
            raise ValueError("住宿需要同时给出入住和退房日期")
        return self


class PlanRequestDraft(Model):
    origin: PlaceHint | None = None
    destination: PlaceHint | None = None
    arrival_date: date | None = None
    relative_day: Literal["today", "tomorrow", "day_after_tomorrow"] | None = None
    arrival_clock: str | None = None
    earliest_departure: AwareDatetime | None = None
    transport: Transport = Field(default_factory=Transport)
    hotel: HotelVisit | None = None
    departure_hub: PlaceHint | None = None
    arrival_hub: PlaceHint | None = None


class PlanRequest(Model):
    origin: Place
    destination: Place
    arrive_by: AwareDatetime
    earliest_departure: AwareDatetime | None = None
    transport: Transport
    hotel: HotelVisit | None = None
    departure_hub: Place | None = None
    arrival_hub: Place | None = None


class HotelCandidate(Model):
    place: Place
    rating: Decimal | None = None
    distance_m: int | None = None
    distance_kind: Literal["poi_radius", "straight_line"] = "poi_radius"
    room_price: Money | None = None
    deep_link: str


class RouteOption(Model):
    mode: str
    origin: Place
    destination: Place
    duration_min: int = Field(ge=0)
    route_id: str | None = None
    provider_duration_seconds: int | None = Field(default=None, ge=0)
    cost: Money | None = None
    cost_source: Source | None = None
    source: Source
    deep_link: str
    modes: tuple[str, ...] = ()
    line_names: tuple[str, ...] = ()
    depart_at: AwareDatetime | None = None
    arrive_at: AwareDatetime | None = None
    time_verified: bool = False
    duration_time_verified: bool = False
    issues: tuple[str, ...] = ()


class FlightQuote(Model):
    cabin_class: str
    cabin_name: str
    cabin_code: str | None = None
    base_fare: Decimal = Field(ge=0, allow_inf_nan=False)
    tax: Decimal = Field(ge=0, allow_inf_nan=False)
    fuel_fee: Decimal = Field(ge=0, allow_inf_nan=False)
    currency: Literal["CNY"] = "CNY"

    @property
    def total(self):
        return self.base_fare + self.tax + self.fuel_fee


class ScheduledService(Model):
    id: str
    mode: str
    number: str
    service_date: date
    origin: Place
    destination: Place
    scheduled_departure: AwareDatetime
    scheduled_arrival: AwareDatetime
    estimated_departure: AwareDatetime | None = None
    estimated_arrival: AwareDatetime | None = None
    provider_forecast_departure: AwareDatetime | None = None
    provider_forecast_arrival: AwareDatetime | None = None
    checkin_cutoff: AwareDatetime | None = None
    status: str | None = None
    fare: Money | None = None
    fare_class: str | None = None
    fare_complete: bool = True
    flight_quote: FlightQuote | None = None
    availability: str | None = None
    source: Source
    fare_source: Source | None = None
    deep_link: str
    link_kind: Literal["native", "search_fallback"] = "search_fallback"

    @model_validator(mode="after")
    def ordered(self):
        if self.scheduled_departure >= self.scheduled_arrival:
            raise ValueError("班次发车时间须早于到达时间")
        return self


Trigger = Literal["hotel_rank", "transfer_risk", "hotel_feasibility"]


class EvidenceRequest(Model):
    trigger: Trigger
    node_ids: tuple[str, ...]
    area_ids: tuple[str, ...]
    entity_ids: tuple[str, ...]
    keywords: tuple[str, ...]
    criteria: tuple[str, ...]
    time_window: tuple[AwareDatetime, AwareDatetime] | None = None
    top_k: int = Field(default=3, gt=0, le=10)


class EvidenceHit(Model):
    trigger: Trigger
    title: str
    source_url: str
    snippet: str
    entity_id: str
    relevance_score: float
    score_kind: str
    retrieved_at: AwareDatetime
    published_at: date | None = None


EvidenceStatus = Literal["ok", "no_evidence", "unavailable"]


class EvidenceResult(Model):
    node_ids: tuple[str, ...]
    status: EvidenceStatus
    hits: tuple[EvidenceHit, ...] = ()
    deep_link: str | None = None


class Uncertainty(Model):
    precision: Literal["exact", "area_estimate"]
    reasons: tuple[str, ...] = ()
    flags: tuple[Literal["wait_time_unknown", "operating_window_unverified", "duration_time_basis_unverified"], ...] = ()


class NodePresentation(Model):
    title: str | None = None
    duration_basis: Literal["assumed"] | None = None
    hotel_role: Literal["day_stop", "overnight_stay"] | None = None
    notes: tuple[str, ...] = ()


class TimeNode(Model):
    id: str
    layer: Literal["anchor", "local", "hotel", "scheduled", "terminal", "wait"]
    label: str
    status: Literal["ok", "conditional"] = "ok"
    from_place: Place
    to_place: Place
    latest_arrival: AwareDatetime
    downstream_deadline: AwareDatetime
    duration_range: tuple[int, int]
    planned_minutes: int
    route_id: str | None = None
    provider_duration_seconds: int | None = Field(default=None, ge=0)
    pickup_wait_buffer_minutes: int | None = Field(default=None, ge=0)
    cost_range: Money | None = None
    cost_source: Source | None = None
    accumulated_cost: AccumulatedCost = Field(default_factory=AccumulatedCost)
    uncertainty: Uncertainty
    source: tuple[Source, ...]
    evidence: tuple[EvidenceHit, ...] = ()
    evidence_status: dict[Trigger, EvidenceStatus] = Field(default_factory=dict)
    presentation: NodePresentation | None = None
    deep_link: str | None = None
    service: ScheduledService | None = None
    hotel: HotelCandidate | None = None


class PlanVariant(Model):
    profile: str
    mode: str
    status: Literal["ok", "conditional", "unavailable"]
    latest_departure: AwareDatetime | None = None
    nodes: tuple[TimeNode, ...] = ()
    issues: tuple[str, ...] = ()


class Comparison(Model):
    mode: str
    departure_delta_minutes: int | None = None
    conservative_cost: AccumulatedCost | None = None
    compact_cost: AccumulatedCost | None = None
    conservative_cost_sources: tuple[Source, ...] = ()
    compact_cost_sources: tuple[Source, ...] = ()
    cost_notes: tuple[str, ...] = ()


class PlanningOptions(Model):
    departure_hubs: tuple[str, ...] = ()
    arrival_hubs: tuple[str, ...] = ()
    available_modes: tuple[str, ...] = ()


class PlanResult(Model):
    schema_version: Literal["1"] = "1"
    status: Literal["ok", "partial", "needs_input", "unavailable"]
    request: PlanRequest | None = None
    variants: tuple[PlanVariant, ...] = ()
    planning_options: PlanningOptions | None = None
    place_choices: tuple[PlaceChoice, ...] = ()
    comparison: tuple[Comparison, ...] = ()
    issues: tuple[str, ...] = ()
