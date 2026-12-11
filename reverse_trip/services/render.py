from reverse_trip.models import PlanResult


def cost_text(cost):
    if cost is None:
        return "未核实"
    amount = f"¥{cost.low}" if cost.low == cost.high else f"¥{cost.low}–{cost.high}"
    if cost.note:
        return f"{amount}（{cost.note}）"
    return f"{amount}（估价）" if cost.basis == "estimate" else amount


def accumulated_text(cost):
    if cost is None:
        return "未核实"
    if cost.unverified_node_ids and cost.known_high == 0:
        return "未核实"
    text = f"¥{cost.known_low}" if cost.known_low == cost.known_high else f"¥{cost.known_low}–{cost.known_high}"
    return f"{text}（已知小计，另有{len(cost.unverified_node_ids)}段未核实）" if cost.unverified_node_ids else text


def source_name(item):
    name = f"{item.provider}/{item.tool}"
    return f"{name} {item.field}" if item.field else name


def place_description(place):
    return " · ".join(dict.fromkeys(filter(None, (place.name, place.city, place.district, place.address))))


def render(result: PlanResult):
    status = {"ok": "完成", "partial": "部分核实", "needs_input": "待补充信息", "unavailable": "待核实"}
    lines = [f"规划状态　{status[result.status]}"]
    if result.request:
        request = result.request
        lines.append(f"{request.origin.name} → {request.destination.name}　到达锚点 {request.arrive_by:%Y-%m-%d %H:%M %Z}")
    for choice in result.place_choices:
        lines.append(f"「{choice.query}」的候选地点")
        lines.extend(f"  {place_description(place)}　match_id {place.id}" for place in choice.candidates)
    for variant in result.variants:
        profile = "稳妥" if variant.profile == "conservative" else "紧凑"
        time = variant.latest_departure.strftime("%Y-%m-%d %H:%M %Z") if variant.latest_departure else "未核实"
        lines.extend(("", f"{variant.mode} · {profile}　最晚出发 {time}"))
        for node in variant.nodes:
            presentation = node.presentation
            title = presentation.title if presentation and presentation.title else node.label
            lines.append(f"  {node.latest_arrival:%m-%d %H:%M}　{title}　{node.from_place.name} → {node.to_place.name}")
            duration = f"{node.planned_minutes} 分钟"
            if presentation and presentation.duration_basis == "assumed":
                duration += "（assumed，假设值）"
            if node.provider_duration_seconds is not None:
                minutes, seconds = divmod(node.provider_duration_seconds, 60)
                duration += f"（路线上游估算 {minutes} 分 {seconds} 秒）"
            if node.pickup_wait_buffer_minutes:
                duration += f"，含 {node.pickup_wait_buffer_minutes} 分钟叫车等待缓冲"
            lines.append(f"    {duration}　单段 {cost_text(node.cost_range)}　累计 {accumulated_text(node.accumulated_cost)}")
            lines.append("    来源　" + "、".join(f"{source_name(item)} ({item.retrieved_at.isoformat()})" for item in node.source))
            if node.cost_source:
                lines.append(f"    费用来源　{source_name(node.cost_source)}")
            if node.service:
                service = node.service
                lines.append(f"    计划 {service.scheduled_departure:%m-%d %H:%M} → {service.scheduled_arrival:%m-%d %H:%M}　"
                             f"{service.status or ''} {service.fare_class or '票价未核实'}　{service.availability or '余票未核实'}")
                if service.mode == "flight":
                    if service.estimated_departure or service.estimated_arrival:
                        dep = service.estimated_departure.strftime("%m-%d %H:%M") if service.estimated_departure else "未核实"
                        arr = service.estimated_arrival.strftime("%m-%d %H:%M") if service.estimated_arrival else "未核实"
                        lines.append(f"    运行预计　{dep} → {arr}")
                    if service.provider_forecast_departure and service.provider_forecast_arrival:
                        lines.append(f"    飞常准预测　{service.provider_forecast_departure:%m-%d %H:%M} → "
                                     f"{service.provider_forecast_arrival:%m-%d %H:%M}")
                    elif service.provider_forecast_arrival:
                        lines.append(f"    飞常准预测到达　{service.provider_forecast_arrival:%m-%d %H:%M}")
                    if service.checkin_cutoff:
                        lines.append(f"    上游值机截止　{service.checkin_cutoff:%m-%d %H:%M}")
                    if service.flight_quote:
                        quote = service.flight_quote
                        lines.append(f"    舱位报价　{quote.cabin_name} {quote.cabin_code or quote.cabin_class}　"
                                     f"票面 ¥{quote.base_fare} + 基建费 ¥{quote.tax} + 燃油费 ¥{quote.fuel_fee}")
            if node.hotel:
                hotel = node.hotel
                basis = "直线距离" if hotel.distance_kind == "straight_line" else "周边搜索距离"
                distance = f"{hotel.distance_m} 米（{basis}）" if hotel.distance_m is not None else "未核实"
                rating = str(hotel.rating) if hotel.rating is not None else "未核实"
                lines.append(f"    酒店　评分 {rating}　距离 {distance}　房价 {cost_text(hotel.room_price)}")
                if presentation and presentation.hotel_role == "overnight_stay":
                    lines.append("    酒店角色　过夜住宿")
            if node.uncertainty.precision == "area_estimate":
                lines.append("    地点采用片区/地标估算，步行最后一公里请核对入口。")
            for note in node.uncertainty.reasons:
                prefix = "有条件　" if node.status == "conditional" else ""
                lines.append(f"    {prefix}{note}")
            if presentation:
                lines.extend(f"    {note}" for note in presentation.notes)
            if node.deep_link:
                lines.append(f"    查询　{node.deep_link}")
            for hit in node.evidence:
                lines.append(f"    证据　{hit.snippet}　{hit.source_url}")
    if result.comparison:
        lines.extend(("", "双方案对比"))
        for item in result.comparison:
            delta = str(item.departure_delta_minutes) if item.departure_delta_minutes is not None else "未核实"
            lines.append(f"  {item.mode}　紧凑可晚出发 {delta} 分钟　稳妥 {accumulated_text(item.conservative_cost)}　紧凑 {accumulated_text(item.compact_cost)}")
            sources = tuple(dict.fromkeys(source_name(src) for src in (*item.conservative_cost_sources, *item.compact_cost_sources)))
            notes = list(item.cost_notes)
            if sources:
                notes.append(f"费用来源 {'、'.join(sources)}")
            if notes:
                lines.append("    " + "　".join(notes))
    for issue in result.issues:
        lines.append(f"  · {issue}")
    return "\n".join(lines)
