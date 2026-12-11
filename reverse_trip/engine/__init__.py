from datetime import UTC, timedelta
from decimal import Decimal
from math import ceil

from reverse_trip.models import (AccumulatedCost, EvidenceRequest, Money, PlanVariant,
                                 Source, TimeNode, Uncertainty)


FREE = Money(low=Decimal(0), high=Decimal(0), basis="free")
CONDITIONAL_REASONS = {"夜间或跨日等待场所需确认", "寄存或提前入住政策需确认",
                       "余票或报价未核实", "入住与退房营业时段需确认", "税费未核实"}


def offset(value, minutes):
    return (value.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(value.tzinfo)


def minutes_between(start, end):
    return ceil((end.astimezone(UTC) - start.astimezone(UTC)).total_seconds() / 60)


class ReverseEngine:
    def __init__(self, request, profile, config, now):
        self.request = request
        self.profile = profile
        self.rules = config["profiles"][profile]
        self.modes = config["modes"]
        self.policy = Source(provider="planner", tool=f"buffer_policy:{profile}", retrieved_at=now)
        self.now = now

    def node(self, nodes, layer, label, origin, destination, deadline, duration,
             applied_range=None, cost=FREE, source=(), reasons=(), link=None,
             latest=None, service=None, hotel=None, flags=(), cost_source=None, provider_seconds=None,
             pickup_wait=None, route_id=None):
        if duration < 0:
            raise ValueError("倒推时间进入了未来的下游段")
        key = f"{self.profile}:{len(nodes)}:{layer}:{origin.id}:{destination.id}:{deadline.isoformat()}:{label}"
        cumulative = nodes[-1].accumulated_cost if nodes else AccumulatedCost()
        if cost is None:
            cumulative = cumulative.model_copy(update={"unverified_node_ids": (*cumulative.unverified_node_ids, key)})
            reasons = (*reasons, "费用未核实，上游未提供该段可核实费用")
        else:
            cumulative = cumulative.model_copy(update={"known_low": cumulative.known_low + cost.low,
                                                       "known_high": cumulative.known_high + cost.high})
            if service and not service.fare_complete:
                cumulative = cumulative.model_copy(update={"unverified_node_ids": (*cumulative.unverified_node_ids, key)})
        precision = "exact" if origin.precision == destination.precision == "exact" else "area_estimate"
        conditional = bool(flags or CONDITIONAL_REASONS.intersection(reasons) or cost is None)
        return (*nodes, TimeNode(id=key, layer=layer, label=label, from_place=origin,
                                to_place=destination, latest_arrival=latest or offset(deadline, -duration),
                                downstream_deadline=deadline, duration_range=applied_range or (duration, duration),
                                status="conditional" if conditional else "ok", pickup_wait_buffer_minutes=pickup_wait,
                                planned_minutes=duration, route_id=route_id, provider_duration_seconds=provider_seconds,
                                cost_range=cost, cost_source=cost_source, accumulated_cost=cumulative,
                                uncertainty=Uncertainty(precision=precision, reasons=reasons, flags=flags), source=source,
                                deep_link=link, service=service, hotel=hotel))

    def anchor(self):
        place = self.request.destination
        source = Source(provider="user", tool="arrive_by", retrieved_at=self.now)
        return self.node((), "anchor", "到达锚点", place, place, self.request.arrive_by, 0,
                         source=(source, place.source))

    def route(self, nodes, route):
        deadline = nodes[-1].latest_arrival
        if route.arrive_at is not None and route.arrive_at > deadline:
            return None
        duration = ceil(route.duration_min * self.rules["local_factor"])
        reasons = list(route.issues)
        flags = []
        pickup_wait = None
        if not route.duration_time_verified:
            flags.append("duration_time_basis_unverified")
            reasons.append("耗时为查询时刻路况估算，非目标时刻")
        if "taxi" in route.modes or route.mode == "taxi":
            flags.append("wait_time_unknown")
            pickup_wait = self.rules["taxi_pickup_wait_minutes"]
            duration += pickup_wait
            reasons.append(f"实际叫车等待未核实，稳妥方案另留 {pickup_wait} 分钟叫车缓冲" if pickup_wait
                           else "实际叫车等待未核实，紧凑方案未计入叫车等待")
            if deadline.hour in {7, 8, 9, 17, 18, 19}:
                reasons.append("通勤高峰路况可能波动")
        if route.mode in {"bus", "metro"} and not route.time_verified:
            flags.append("operating_window_unverified")
            reasons.append("目标时刻的运营窗口未核实，高德未返回该时刻班次运营状态，按常规路线估算")
        latest = offset(deadline, -duration)
        if route.depart_at is not None:
            latest = min(latest, route.depart_at)
        actual_duration = minutes_between(latest, deadline)
        charge_source = (route.cost_source or route.source) if route.cost is not None else None
        sources = tuple(dict.fromkeys((route.source, charge_source, self.policy)))
        label = " / ".join((route.mode, *route.line_names))
        return self.node(nodes, "local", label, route.origin, route.destination, deadline,
                         actual_duration, (route.duration_min, max(route.duration_min, actual_duration)),
                         route.cost, tuple(item for item in sources if item is not None), tuple(dict.fromkeys(reasons)),
                         route.deep_link, latest=latest, flags=tuple(flags), cost_source=charge_source,
                         provider_seconds=route.provider_duration_seconds, pickup_wait=pickup_wait, route_id=route.route_id)

    def hotel(self, nodes, candidate):
        place = candidate.place
        end = nodes[-1].latest_arrival
        minutes = self.rules["hotel_minutes"]
        visit = self.request.hotel
        cost = FREE
        reasons = ["酒店办理时间采用规划缓冲"]
        if visit.checkin_date:
            # Checkout bound is the onward departure. Reserve a full visit window each night.
            nights = (visit.checkout_date - visit.checkin_date).days
            if end.date() != visit.checkout_date:
                return None
            # Use local wall time when shifting a calendar-date stay.
            arrival = end - timedelta(days=nights)
            minutes += minutes_between(arrival, end)
            cost = candidate.room_price
            reasons.append("入住与退房营业时段需确认")
        if visit.purpose in {"drop_bags", "early_checkin"}:
            reasons.append("寄存或提前入住政策需确认")
            if not visit.checkin_date:
                cost = None
        return self.node(nodes, "hotel", "酒店停靠", place, place, end, minutes, cost=cost,
                         source=(place.source, self.policy), reasons=tuple(reasons),
                         link=candidate.deep_link, hotel=candidate)

    def terminal(self, nodes, place, minutes, label, link=None):
        return self.node(nodes, "terminal", label, place, place, nodes[-1].latest_arrival, minutes,
                         source=(self.policy,), reasons=("缓冲采用规划配置",), link=link)

    def arrival_terminal(self, nodes, place, mode):
        return self.terminal(nodes, place, self.modes[mode]["arrival_min"], "抵达枢纽后出站或提取行李")

    def scheduled(self, nodes, service):
        mode = self.modes[service.mode]
        status = (service.status or "").lower()
        if any(flag in status for flag in ("取消", "cancel", "备降", "divert")):
            return None
        arrival = service.estimated_arrival or service.scheduled_arrival
        departure = min(service.estimated_departure or service.scheduled_departure, service.scheduled_departure)
        deadline = nodes[-1].latest_arrival
        if arrival > deadline or departure >= arrival or departure <= self.now:
            return None
        wait = minutes_between(arrival, deadline)
        if wait:
            reasons = ("夜间或跨日等待场所需确认",) if wait > 240 or arrival.date() != deadline.date() else ()
            nodes = self.node(nodes, "wait", "衔接等待", service.destination, service.destination,
                              deadline, wait, cost=None if reasons else FREE, source=(service.source,),
                              reasons=reasons, latest=arrival)
        duration = minutes_between(departure, arrival)
        issues = ("余票或报价未核实",) if service.fare is None or not service.availability else ()
        if service.fare is not None and not service.fare_complete:
            issues += ("税费未核实",)
        sources = (service.source, service.fare_source) if service.fare_source else (service.source,)
        nodes = self.node(nodes, "scheduled", service.number, service.origin, service.destination,
                          arrival, duration, cost=service.fare, source=sources, reasons=issues,
                          link=service.deep_link, latest=departure, service=service, cost_source=service.fare_source)
        return self.terminal(nodes, service.origin, mode["departure_min"] + self.rules["station_extra"],
                             "出发枢纽安检与检票缓冲", service.deep_link)

    def finalize(self, mode, nodes, issues=()):
        bound = max(self.now, self.request.earliest_departure or self.now)
        departure = nodes[-1].latest_arrival
        if departure < bound:
            return None
        for downstream, upstream in zip(nodes, nodes[1:]):
            if upstream.downstream_deadline > downstream.latest_arrival:
                raise ValueError("时间轴未满足下游截止约束")
        conditional = any(node.status == "conditional" for node in nodes)
        return PlanVariant(profile=self.profile, mode=mode, status="conditional" if conditional else "ok",
                           latest_departure=departure, nodes=nodes, issues=tuple(issues))


def evidence_requests(variant):
    tasks = []
    for node in variant.nodes:
        place = node.from_place
        basis = dict(node_ids=(node.id,), area_ids=(place.city_code,), entity_ids=(place.id,),
                     keywords=(place.name, node.to_place.name, node.label),
                     time_window=(node.latest_arrival, node.downstream_deadline))
        if node.hotel:
            tasks.extend((EvidenceRequest(trigger="hotel_rank", criteria=("安静", "卫生", "步行便利"), **basis),
                          EvidenceRequest(trigger="hotel_feasibility", criteria=("寄存", "提前入住"), **basis)))
        if node.layer == "local" and (node.latest_arrival.hour < 7 or node.latest_arrival.hour >= 21
                                      or "operating_window_unverified" in node.uncertainty.flags):
            tasks.append(EvidenceRequest(trigger="transfer_risk", criteria=("首末班", "夜间候车", "班次间隔"), **basis))
    return tuple(tasks)
