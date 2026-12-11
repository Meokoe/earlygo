from reverse_trip.models import NodePresentation, PlanResult


WAIT_NOTE = "受同一班次约束，紧凑方案压缩酒店停靠后车站等待相应增加"
ASSUMED_STOP_NOTE = "停靠时间按可寄存假设估算；若酒店不支持寄存，需改为先入住或调整锚点"
OVERNIGHT_NOTE = "跨日方案需过夜，住宿费用另计，当前累计费用不含过夜住宿"
EARLY_FORECAST_NOTE = "按计划到达推演；预测到达更早，若实际提前到达接驳缓冲更充裕"
LANDING_WAIT_NOTE = "这段余量可用于额外等行李、找路或接驳缓冲。基础出站取行李缓冲单列。"


def arrival_transfer(variant):
    for index, node in enumerate(variant.nodes):
        if node.service:
            connector = next((item for item in reversed(variant.nodes[:index]) if item.layer == "local"), None)
            return node.service, connector
    return None, None


def itinerary_key(variant):
    hotel = next((node.hotel.place.id for node in variant.nodes if node.hotel), None)
    service, connector = arrival_transfer(variant)
    return (variant.mode, hotel, service.destination.id if service else None,
            connector.label.partition(" / ")[0] if connector else None)


def segments(variant):
    for index, node in enumerate(variant.nodes):
        if node.service:
            previous = variant.nodes[index - 1] if index else None
            wait = previous if previous and previous.layer == "wait" and previous.to_place.id == node.to_place.id else None
            hotel = next((item for item in variant.nodes[:index] if item.hotel), None)
            return node.service, wait, hotel
    return None, None, None


def flight_presentation(node):
    service = node.service
    if node.downstream_deadline != service.scheduled_arrival:
        note = "按运行预计到达时刻推演，飞常准预测单列"
    elif service.provider_forecast_arrival < service.scheduled_arrival:
        note = EARLY_FORECAST_NOTE
    else:
        note = "按计划到达推演，飞常准预测单列"
    return NodePresentation(notes=(note,))


def present(result: PlanResult) -> PlanResult:
    conservatively_planned = {}
    for variant in result.variants:
        if variant.profile != "conservative":
            continue
        service, wait, hotel = segments(variant)
        if service and hotel:
            conservatively_planned[itinerary_key(variant), service.id] = (
                hotel.planned_minutes, wait.planned_minutes if wait else 0,
            )

    variants = []
    for variant in result.variants:
        service, wait, hotel = segments(variant)
        counterpart = conservatively_planned.get((itinerary_key(variant), service.id)) if service and hotel else None
        explain_wait = (variant.profile == "compact" and wait is not None and counterpart is not None
                        and hotel.planned_minutes < counterpart[0] and wait.planned_minutes > counterpart[1])
        hotel_request = result.request.hotel if result.request else None
        overnight_fallback = (wait is not None and wait.latest_arrival.date() < wait.downstream_deadline.date()
                              and hotel_request is not None and hotel_request.checkin_date is None)
        nodes = []
        for node in variant.nodes:
            if node.hotel:
                assumed = node.evidence_status.get("hotel_feasibility") == "no_evidence"
                notes = (ASSUMED_STOP_NOTE,) if assumed else ()
                if overnight_fallback:
                    notes += (OVERNIGHT_NOTE, "过夜入住安排待确认")
                role = "overnight_stay" if overnight_fallback or (hotel_request and hotel_request.checkin_date) else "day_stop"
                presentation = NodePresentation(duration_basis="assumed" if assumed else None, hotel_role=role, notes=notes)
                node = node.model_copy(update={"presentation": presentation})
            elif node is wait:
                notes = (WAIT_NOTE,) if explain_wait else ()
                if service.mode == "flight":
                    node = node.model_copy(update={"presentation": NodePresentation(
                        title="落地后额外等待", notes=(*notes, LANDING_WAIT_NOTE))})
                elif notes:
                    node = node.model_copy(update={"presentation": NodePresentation(notes=notes)})
            elif node.service and node.service.mode == "flight" and node.service.provider_forecast_arrival:
                node = node.model_copy(update={"presentation": flight_presentation(node)})
            nodes.append(node)
        variants.append(variant.model_copy(update={"nodes": tuple(nodes)}))
    return result.model_copy(update={"variants": tuple(variants)})
