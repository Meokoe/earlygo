from datetime import datetime
from typing import Literal

from langchain.tools import tool

from reverse_trip.engine import ReverseEngine, evidence_requests
from reverse_trip.models import (EvidenceRequest, HotelCandidate, Model, Place, PlanRequest, PlanVariant,
                                 RouteOption, ScheduledService, TimeNode, ToolResult)
from reverse_trip.tools.maps import HotelArgs, LocalArgs, ResolveArgs
from reverse_trip.tools.schedules import HubArgs, ServiceArgs


class EngineArgs(Model):
    action: Literal["anchor", "route", "hotel", "arrival_terminal", "scheduled", "finish"]
    request: PlanRequest
    profile: str
    now: datetime
    nodes: tuple[TimeNode, ...] = ()
    route: RouteOption | None = None
    hotel: HotelCandidate | None = None
    service: ScheduledService | None = None
    place: Place | None = None
    mode: str | None = None


class EngineResult(Model):
    nodes: tuple[TimeNode, ...] | None = None
    variant: PlanVariant | None = None
    evidence: tuple[EvidenceRequest, ...] = ()
    deep_link: str | None = None


def registry(settings, maps, schedules, rag):
    @tool(args_schema=ResolveArgs)
    async def resolve_place(place):
        """Resolve a location from real map data."""
        return await maps.resolve(place)

    @tool(args_schema=HubArgs)
    async def list_hubs(place, modes, override=None):
        """Find candidate hubs in enabled scheduled transport sources."""
        return await schedules.hubs(place, modes, override)

    @tool(args_schema=LocalArgs)
    async def query_local_routes(origin, destination, mode_ids, arrive_by):
        """Retrieve walk, bus, metro and ride route estimates from AMap."""
        return await maps.routes(origin, destination, mode_ids, arrive_by)

    @tool(args_schema=HotelArgs)
    async def search_hotels(near, hotel=None, radius_m=5000, limit=3):
        """Retrieve genuine hotel POIs without making reservations."""
        return await maps.hotels(near, hotel, radius_m, limit)

    @tool(args_schema=ServiceArgs)
    async def query_rail(origin, destination, service_date):
        """Read 12306 schedules with fares and seat availability."""
        return await schedules.rail(origin, destination, service_date)

    @tool(args_schema=ServiceArgs)
    async def query_flights(origin, destination, service_date):
        """Read VariFlight schedules, status and matching quotes."""
        return await schedules.flights(origin, destination, service_date)

    class RagArgs(Model):
        request: EvidenceRequest

    @tool(args_schema=RagArgs)
    async def retrieve_evidence(request):
        """Search the read-only text index for a requested soft decision."""
        return await rag.retrieve(request)

    @tool(args_schema=EngineArgs)
    def reverse_plan_step(action, request, profile, now, nodes=(), route=None, hotel=None,
                          service=None, place=None, mode=None):
        """Compute one reverse step using supplied facts and local policy."""
        engine = ReverseEngine(request, profile, settings.config, now)
        if action == "finish":
            variant = engine.finalize(mode, nodes)
            return EngineResult(variant=variant, evidence=evidence_requests(variant) if variant else (),
                                deep_link=next((node.deep_link for node in reversed(nodes) if node.deep_link), None))
        operations = {"anchor": lambda: engine.anchor(), "route": lambda: engine.route(nodes, route),
                      "hotel": lambda: engine.hotel(nodes, hotel),
                      "arrival_terminal": lambda: engine.arrival_terminal(nodes, place, mode),
                      "scheduled": lambda: engine.scheduled(nodes, service)}
        calculated = operations[action]()
        return EngineResult(nodes=calculated, deep_link=calculated[-1].deep_link if calculated else None)

    items = (resolve_place, list_hubs, query_local_routes, search_hotels, query_rail, query_flights,
             retrieve_evidence, reverse_plan_step)
    return {item.name: item for item in items}
