import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from reverse_trip.chains import InputNeeded, PlaceChoicesNeeded, normalize, parse_intent
from reverse_trip.engine import evidence_requests, minutes_between
from reverse_trip.models import Comparison, PlanningOptions, PlanRequest, PlanRequestDraft, PlanResult, PlanVariant
from reverse_trip.services.presentation import itinerary_key
from reverse_trip.tools import EngineArgs
from reverse_trip.tools.maps import HotelArgs, LocalArgs
from reverse_trip.tools.schedules import HubArgs, ServiceArgs


class State(TypedDict, total=False):
    input: str | PlanRequestDraft | PlanRequest
    request: PlanRequest
    local_modes: tuple[str, ...]
    scheduled_modes: tuple[str, ...]
    conservative: tuple[PlanVariant, ...]
    compact: tuple[PlanVariant, ...]
    result: PlanResult


class Planner:
    def __init__(self, settings, tools, *, now=None):
        self.settings = settings
        self.tools = tools
        self.now = now if now is not None else datetime.now(settings.zone)
        self.request = None
        self.pending = {}
        self.issues = set()
        self.completed = {}
        self.schedule_outcomes = {}
        self.departure_hubs = {}
        self.arrival_hubs = {}
        self.available_modes = set()

    async def cached_result(self, name, args):
        key = (name, args.model_dump_json())
        if key not in self.pending:
            self.pending[key] = asyncio.create_task(self.tools[name].ainvoke(args.model_dump()))
        result = await self.pending[key]
        self.issues.update(result.issues)
        return result

    async def cached(self, name, args):
        return (await self.cached_result(name, args)).data or []

    async def route_result(self, origin, destination, modes):
        # AMap uses query-time estimates here, so both profiles and dates can share the same lookup.
        args = LocalArgs(origin=origin, destination=destination, mode_ids=modes,
                         arrive_by=self.now.replace(hour=0, minute=0, second=0, microsecond=0))
        result = await self.cached_result("query_local_routes", args)
        if not result.data:
            return result
        self.available_modes.update(route.mode for route in result.data)
        # Both profiles reuse each exact candidate from this request's cached map response.
        lookup = sha256(args.model_dump_json().encode()).hexdigest()
        routes = [route.model_copy(update={"route_id": f"{lookup}:{index}"}) for index, route in enumerate(result.data)]
        return result.model_copy(update={"data": routes})

    async def routes(self, origin, destination, modes):
        return (await self.route_result(origin, destination, modes)).data or []

    def keep_variant(self, variant):
        best = self.completed.setdefault(variant.profile, {})
        key = itinerary_key(variant)
        previous = best.get(key)
        if previous is None or variant_key(variant) > variant_key(previous):
            best[key] = variant

    def planning_options(self, variants):
        modes = self.available_modes | {variant.mode for variant in variants}
        return PlanningOptions(departure_hubs=tuple(self.departure_hubs), arrival_hubs=tuple(self.arrival_hubs),
                               available_modes=tuple(mode for mode in self.settings.modes if mode in modes))

    def step(self, request, profile, action, **kwargs):
        args = EngineArgs(action=action, request=request, profile=profile, now=self.now, **kwargs)
        return self.tools["reverse_plan_step"].invoke(args.model_dump())

    async def resolve(self, state):
        try:
            draft = state["input"]
            if isinstance(draft, str):
                draft = await parse_intent(draft, self.settings, self.now)
            request = await normalize(draft, self.settings,
                                      lambda args: self.tools["resolve_place"].ainvoke(args.model_dump()), self.now)
        except PlaceChoicesNeeded as error:
            return {"result": PlanResult(status="needs_input", issues=(str(error),), place_choices=error.choices)}
        except (InputNeeded, ValueError) as error:
            return {"result": PlanResult(status="needs_input", issues=(str(error),))}
        except RuntimeError as error:
            return {"result": PlanResult(status="unavailable", issues=(str(error),))}
        self.request = request
        requested = request.transport
        ordered = tuple(dict.fromkeys((*requested.preferred_modes, *self.settings.modes)))
        allowed = requested.allowed_modes or ordered
        if requested.preferred_modes and not requested.allow_fallback and not requested.allowed_modes:
            allowed = requested.preferred_modes
        if requested.high_speed_only:
            allowed = tuple(mode for mode in allowed if self.settings.modes[mode]["kind"] == "route") + ("rail",)
        same_city = request.origin.city == request.destination.city
        scheduled = tuple(mode for mode in ordered if mode in allowed and self.settings.modes[mode]["kind"] == "scheduled"
                          and (not same_city or mode in requested.preferred_modes or requested.high_speed_only
                               or request.departure_hub or request.arrival_hub))
        local = tuple(mode for mode in ordered if mode in allowed and self.settings.modes[mode]["kind"] == "route")
        if not same_city and not local and not requested.allowed_modes:
            local = tuple(mode for mode in ordered if self.settings.modes[mode]["kind"] == "route")
        if scheduled and not local:
            local = tuple(mode for mode in self.settings.modes if self.settings.modes[mode]["kind"] == "route")
        if not same_city and not scheduled:
            return {"result": PlanResult(status="needs_input", request=request,
                                         issues=("当前跨城约束需要至少一种已注册的大交通方式",))}
        return {"request": request, "scheduled_modes": scheduled, "local_modes": local}

    def transfer(self, request, profile, nodes, candidates):
        options = [result for route in candidates
                   if (result := self.step(request, profile, "route", nodes=nodes, route=route).nodes)]
        return max(options, key=lambda steps: steps[-1].latest_arrival, default=None)

    async def tail_options(self, request, profile, anchor, modes):
        if request.hotel is None:
            return ((request.destination, anchor),)
        hotels = await self.cached("search_hotels", HotelArgs(near=request.destination, hotel=request.hotel.hotel))
        tails = []
        hotel_routes = await asyncio.gather(*(self.routes(candidate.place, request.destination, modes) for candidate in hotels))
        for candidate, routes in zip(hotels, hotel_routes):
            through = self.transfer(request, profile, anchor, routes)
            if through:
                nodes = self.step(request, profile, "hotel", nodes=through, hotel=candidate).nodes
                if nodes:
                    tails.append((candidate.place, nodes))
        if not tails:
            self.issues.add("目的地附近酒店或接驳资料不足")
        return tuple(tails)

    async def solve(self, state, profile):
        request = state["request"]
        modes = state["local_modes"]
        anchor = self.step(request, profile, "anchor").nodes
        tails = await self.tail_options(request, profile, anchor, modes)
        same_city = request.origin.city == request.destination.city
        if same_city and not request.transport.high_speed_only:
            for place, nodes in tails:
                candidates = await self.routes(request.origin, place, modes)
                for route in candidates:
                    steps = self.step(request, profile, "route", nodes=nodes, route=route).nodes
                    if steps:
                        result = self.step(request, profile, "finish", nodes=steps, mode=route.mode)
                        if result.variant:
                            self.keep_variant(result.variant)
        for mode in state["scheduled_modes"]:
            # Do not consume the shared request budget discovering hubs for a disabled credentialed service.
            if mode == "flight" and self.settings.replay is None and not self.settings.flight_key:
                self.issues.add("flight: auth_required")
                continue
            await self.solve_scheduled(request, profile, modes, mode, tails)
        return tuple(self.completed.get(profile, {}).values())

    async def terminal_windows(self, request, profile, local_modes, mode, tails, hubs):
        for hub in hubs:
            hub_routes = await asyncio.gather(*(self.route_result(hub.place, target, local_modes) for target, _ in tails))
            for (_, tail), routes in zip(tails, hub_routes):
                groups = {}
                for route in routes.data or ():
                    groups.setdefault(route.mode if len(hubs) > 1 else None, []).append(route)
                windows = []
                for options in groups.values():
                    connector = self.transfer(request, profile, tail, options)
                    if connector:
                        windows.append(self.step(request, profile, "arrival_terminal", nodes=connector,
                                                 place=hub.place, mode=mode).nodes)
                windows.sort(key=lambda nodes: nodes[-1].latest_arrival, reverse=True)
                yield hub, windows, routes.status in {"partial", "unavailable"}

    async def solve_scheduled(self, request, profile, local_modes, mode, tails):
        start_result, end_result = await asyncio.gather(
            self.cached_result("list_hubs", HubArgs(place=request.origin, modes=(mode,), override=request.departure_hub)),
            self.cached_result("list_hubs", HubArgs(place=request.destination, modes=(mode,), override=request.arrival_hub)))
        start, end = start_result.data or [], end_result.data or []
        self.departure_hubs.update(dict.fromkeys(hub.place.name for hub in start))
        self.arrival_hubs.update(dict.fromkeys(hub.place.name for hub in end))
        incomplete = any(result.status in {"partial", "unavailable"} for result in (start_result, end_result))
        query_name = self.settings.modes[mode]["tool"]
        stay_days = (request.hotel.checkout_date - request.hotel.checkin_date).days if (
            request.hotel and request.hotel.checkin_date) else 0
        earliest = max(self.now, request.earliest_departure or self.now,
                       request.arrive_by - timedelta(days=stay_days, hours=self.settings.config["lookback_hours"]))
        found = has_deadlines = False
        # Finish viable options at each hub before waiting for the next hub's route data.
        async for hub, windows, route_incomplete in self.terminal_windows(request, profile, local_modes, mode, tails, end):
            incomplete |= route_incomplete
            has_deadlines |= bool(windows)
            for nodes in windows:
                ready, partial = await self.scheduled_window(request, profile, local_modes, mode, query_name,
                                                              start, hub, nodes, earliest)
                found |= ready
                incomplete |= partial
        if not found:
            outcome = "incomplete" if incomplete or not (start and end and has_deadlines) else "no_match"
            self.schedule_outcomes[profile, mode] = outcome

    async def scheduled_window(self, request, profile, local_modes, mode, query_name, start, hub, nodes, earliest):
        incomplete = False
        day = nodes[-1].latest_arrival.date()
        while day >= earliest.date():
            day_found = False
            for origin in start:
                if origin.code == hub.code:
                    continue
                schedules = await self.cached_result(query_name, ServiceArgs(origin=origin, destination=hub, service_date=day))
                incomplete |= schedules.status == "unavailable" or (schedules.status == "partial" and not schedules.data)
                feasible = []
                for service in schedules.data or ():
                    if request.transport.high_speed_only and not service.number.upper().startswith("G"):
                        continue
                    if service.scheduled_departure < earliest:
                        continue
                    steps = self.step(request, profile, "scheduled", nodes=nodes, service=service).nodes
                    if steps:
                        feasible.append(steps)
                for service_steps in sorted(feasible, key=lambda entry: entry[-1].latest_arrival, reverse=True):
                    routes = await self.route_result(request.origin, origin.place, local_modes)
                    incomplete |= routes.status in {"partial", "unavailable"}
                    steps = self.transfer(request, profile, service_steps, routes.data or [])
                    if not steps:
                        continue
                    result = self.step(request, profile, "finish", nodes=steps, mode=mode)
                    if result.variant and result.variant.latest_departure >= earliest:
                        self.keep_variant(result.variant)
                        day_found = True
                        break
            if day_found:
                return True, incomplete
            day -= timedelta(days=1)
        return False, incomplete

    async def conservative(self, state):
        return {"conservative": await self.solve(state, "conservative")}

    async def compact(self, state):
        return {"compact": await self.solve(state, "compact")}

    async def finish(self, state):
        variants = (*state["conservative"], *state["compact"])
        available_modes = {variant.mode for variant in variants}
        for mode in state["scheduled_modes"]:
            outcomes = {outcome for (_, scheduled_mode), outcome in self.schedule_outcomes.items() if scheduled_mode == mode}
            if mode not in available_modes and outcomes:
                summary = ("可查询范围不完整，班次可行性待核实" if "incomplete" in outcomes
                           else "搜索窗口内未找到符合截止时间的班次")
                self.issues.add(f"{mode}: {summary}")
        evidence_by_key = {}
        for variant in variants:
            for request in evidence_requests(variant):
                period = tuple(value.strftime("%Y-%m-%d %H") for value in request.time_window or ())
                key = (request.trigger, request.entity_ids, request.area_ids, request.keywords, period)
                requests = evidence_by_key.setdefault(key, [])
                requests.append(request)
        hits, statuses = {}, {}
        try:
            async with asyncio.timeout(5):
                async def lookup(requests):
                    item = requests[0].model_copy(update={"node_ids": tuple(sorted({node for request in requests
                                                               for node in request.node_ids}))})
                    result = await self.tools["retrieve_evidence"].ainvoke({"request": item.model_dump()})
                    return item.trigger, result

                for trigger, result in await asyncio.gather(*(lookup(items) for items in evidence_by_key.values())):
                    for key in result.node_ids:
                        hits.setdefault(key, []).extend(result.hits)
                        statuses.setdefault(key, {})[trigger] = result.status
                    if result.status != "ok":
                        self.issues.add(f"RAG: {result.status}")
        except TimeoutError:
            self.issues.add("RAG: timeout")
        enriched = []
        for variant in variants:
            nodes = tuple(attach_evidence(node, hits.get(node.id, ()), statuses.get(node.id, {})) for node in variant.nodes)
            status = "conditional" if any(node.status == "conditional" for node in nodes) else variant.status
            enriched.append(variant.model_copy(update={"nodes": nodes, "status": status}))
        variants = tuple(enriched)
        preferred = state["request"].transport.preferred_modes
        variants = tuple(sorted(variants, key=lambda variant: (preferred.index(variant.mode) if variant.mode in preferred
                                  else len(preferred), variant.mode, variant.profile, -hotel_evidence(variant),
                                  -variant.latest_departure.timestamp())))
        comparisons = []
        for mode in dict.fromkeys(variant.mode for variant in variants):
            conservative = next((v for v in variants if v.mode == mode and v.profile == "conservative"), None)
            compact = next((v for v in variants if v.mode == mode and v.profile == "compact"), None)
            comparisons.append(Comparison(mode=mode, departure_delta_minutes=minutes_between(
                conservative.latest_departure, compact.latest_departure) if conservative and compact else None,
                conservative_cost=conservative.nodes[-1].accumulated_cost if conservative else None,
                compact_cost=compact.nodes[-1].accumulated_cost if compact else None,
                conservative_cost_sources=cost_sources(conservative), compact_cost_sources=cost_sources(compact),
                cost_notes=tuple(dict.fromkeys(node.cost_range.note for variant in (conservative, compact) if variant
                                               for node in variant.nodes if node.cost_range and node.cost_range.note))))
        status = "ok" if variants and all(v.status == "ok" for v in variants) and not self.issues else "partial" if variants else "unavailable"
        options = self.planning_options(variants)
        return {"result": PlanResult(status=status, request=state["request"], variants=variants, planning_options=options,
                                     comparison=tuple(comparisons), issues=tuple(sorted(self.issues)))}

    async def run(self, text_or_draft):
        graph = StateGraph(State)
        graph.add_node("resolve", self.resolve)
        graph.add_node("conservative", self.conservative)
        graph.add_node("compact", self.compact)
        graph.add_node("finish", self.finish)
        graph.add_edge(START, "resolve")
        graph.add_conditional_edges("resolve", lambda state: END if "result" in state else ["conservative", "compact"],
                                    [END, "conservative", "compact"])
        graph.add_edge(["conservative", "compact"], "finish")
        graph.add_edge("finish", END)
        try:
            async with asyncio.timeout(self.settings.config["deadline_seconds"]):
                state = await graph.compile().ainvoke({"input": text_or_draft}, config={"recursion_limit": 32})
            return state["result"]
        except TimeoutError:
            variants = tuple(item for profile in ("conservative", "compact")
                             for item in self.completed.get(profile, {}).values())
            return PlanResult(status="partial" if variants else "unavailable", request=self.request, variants=variants,
                              planning_options=self.planning_options(variants),
                              issues=("部分查询超时，已保留完成的方案" if variants else "请求超时", *sorted(self.issues)))
        finally:
            for task in self.pending.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*self.pending.values(), return_exceptions=True)


def variant_key(variant):
    return variant.status == "ok", not variant.nodes[-1].accumulated_cost.unverified_node_ids, variant.latest_departure


def attach_evidence(node, hits, statuses):
    update = {"evidence": tuple(hits), "evidence_status": statuses}
    if node.hotel and statuses.get("hotel_feasibility") == "no_evidence":
        reasons = (*node.uncertainty.reasons, "酒店停靠待确认，未找到该酒店寄存或提前入住的适用证据")
        update.update(status="conditional", uncertainty=node.uncertainty.model_copy(update={"reasons": reasons}))
    return node.model_copy(update=update)


def cost_sources(variant):
    return tuple(dict.fromkeys(node.cost_source for node in variant.nodes if node.cost_source)) if variant else ()


def hotel_evidence(variant):
    return max((hit.relevance_score for node in variant.nodes if node.hotel for hit in node.evidence
                if hit.trigger == "hotel_rank"), default=float("-inf"))
