import os
from datetime import time
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import streamlit as st
from pydantic import ValidationError

from reverse_trip.models import HotelVisit, PlaceHint, PlanRequestDraft, PlanResult, Transport
from reverse_trip.services.presentation import WAIT_NOTE, arrival_transfer, itinerary_key
from reverse_trip.services.render import accumulated_text, cost_text, place_description
from web.plan_display import can_merge, departure_order, profile_text, rail_arrival_comparison, time_range


API = os.getenv("PLAN_API_URL", "http://localhost:8000").rstrip("/")
BRAND_MARK = Path(__file__).with_name("assets") / "earlygo-mark.svg"
BRAND_MARK_SVG = BRAND_MARK.read_text(encoding="utf-8")
PLACE_PICKER = st.components.v2.component(
    "earlygo_place_picker",
    html=Path(__file__).with_name("place_picker.html").read_text(encoding="utf-8"),
    js="\n".join(Path(__file__).with_name(script).read_text(encoding="utf-8")
                 for script in ("map_picker.js", "place_picker.js")),
    isolate_styles=False,
)
PLAN_REQUEST = st.components.v2.component(
    "earlygo_plan_request", html='<span class="plan-request-bridge" hidden></span>',
    js=Path(__file__).with_name("plan_request.js").read_text(encoding="utf-8"), isolate_styles=False,
)
MODES = {"walk": "步行", "bus": "公交", "metro": "地铁", "taxi": "出租车", "rail": "铁路", "flight": "飞机"}
EXAMPLES = {"A": "A · 铁路与酒店", "B": "B · 同城接驳", "C1": "C1 · 飞机优先"}
LOCAL_MODES = ("walk", "bus", "metro", "taxi")
TRANSPORT_TEMPLATES = {
    "custom": ("自定义行程", None, ()),
    "rail": ("铁路优先", "rail", ("rail", *LOCAL_MODES)),
    "local": ("同城接驳", None, LOCAL_MODES),
    "flight": ("飞机优先", "flight", ("flight", *LOCAL_MODES)),
}
PROVIDERS = {"amap": "高德", "rail": "12306", "flight": "飞常准", "engine": "规划规则", "planner": "规划规则", "user": "用户输入"}
STATUSES = {"ok": "已核实", "partial": "部分核实", "needs_input": "待补充信息", "unavailable": "暂无可行方案"}
PLACE_LABELS = {"origin": "起点", "destination": "目的地", "departure_hub": "出发枢纽", "arrival_hub": "到达枢纽"}


def browser_endpoint(path):
    base = os.getenv("PLAN_PUBLIC_API_URL")
    if base is None:
        same_origin = st.context.headers.get("X-EarlyGo-Same-Origin") == "1"
        base = "" if same_origin else API
    return f"{base.rstrip('/')}{path}"


def place_input(template, side, label, default, placeholder, mode, *, city=None):
    key = f"{template}-{side}-place-picker"
    initial = default.model_dump(mode="json") if default else {"text": ""}
    current = st.session_state.get(key, {}).get("value", initial)
    field = PLACE_PICKER(key=key, default={"value": initial}, on_value_change=lambda: None,
                         data={"value": current, "label": label, "placeholder": placeholder,
                               "endpoint": browser_endpoint("/places/suggest"), "mode": mode, "city": city, "side": side,
                               "kind": "hotel" if side == "hotel" else "place"})
    value = field.value or initial
    return PlaceHint.model_validate(value) if value["text"] else PlaceHint(text="待填写").model_copy(update={"text": ""})


def advanced_inputs(template, draft, modes):
    saved = st.session_state.get("advanced-options", {})
    resolved, options = st.session_state.get("detected-options", (None, None))
    with st.expander("高级选项 · 选填"):
        st.caption("已自动识别，可修改" if resolved else "提交后自动识别")
        if resolved:
            st.caption(f"已识别城市　{resolved.origin.city} → {resolved.destination.city}")
        if options and options.departure_hubs:
            st.caption(f"出发候选枢纽　{'、'.join(options.departure_hubs)}")
        if options and options.arrival_hubs:
            st.caption(f"到达候选枢纽　{'、'.join(options.arrival_hubs)}")
        if options and options.available_modes:
            st.caption(f"本次查到的交通方式　{'、'.join(MODES.get(mode, mode) for mode in options.available_modes)}")

        first, last = st.columns(2, gap="small")
        overrides = {}
        for column, side, label, place, hub in (
            (first, "origin", "起点", draft.origin, draft.departure_hub),
            (last, "destination", "目的地", draft.destination, draft.arrival_hub),
        ):
            city_key, hub_key = f"{side}_city", f"{side}_hub"
            detected = getattr(resolved, side).city if resolved else None
            hub_label = "出发枢纽" if side == "origin" else "到达枢纽"
            with column:
                overrides[city_key] = st.text_input(f"{label}城市", value=saved.get(city_key, place.city if place else None) or "",
                                                    placeholder=f"自动 · {detected}" if detected else "自动识别",
                                                    key=f"{template}-{city_key}").strip()
                overrides[hub_key] = st.text_input(hub_label, value=saved.get(hub_key, hub.text if hub else ""),
                                                   placeholder="自动选择车站或机场", key=f"{template}-{hub_key}").strip()
        allowed_key = f"{template}-allowed"
        default_allowed = None if allowed_key in st.session_state else saved.get("allowed", draft.transport.allowed_modes)
        overrides["allowed"] = st.multiselect("可用方式（留空自动选择）", modes, default=default_allowed,
                                             key=allowed_key, format_func=lambda mode: MODES.get(mode, mode))
        overrides["high_speed_only"] = st.checkbox("只坐高铁（G 字头）", key=f"{template}-high-speed",
                                                  value=saved.get("high_speed_only", draft.transport.high_speed_only))
        overrides["fallback"] = st.checkbox("允许使用其他方式", key=f"{template}-fallback",
                                           value=saved.get("fallback", draft.transport.allow_fallback))
    return overrides


def hub_hint(name, city, sample):
    if not name:
        return None
    if sample and name == sample.text and (not city or city == sample.city):
        return sample
    return PlaceHint(text=name, city=city or None)


def choose_places(template, hints):
    pending = False
    for field, choice in st.session_state.get("place-choices", {}).items():
        hint = hints.get(field)
        if hint is None or (hint.text, hint.city) != (choice.query, choice.city):
            continue
        places = {place.id: place for place in choice.candidates}
        labels = {key: place_description(place) for key, place in places.items()}
        duplicate_labels = {label for label in labels.values() if tuple(labels.values()).count(label) > 1}
        for key, label in labels.items():
            if label in duplicate_labels:
                labels[key] = f"{label} · {places[key].coordinates}"
        identity = hash((hint.text, hint.city, tuple(places)))
        chosen = st.selectbox(f"确认{PLACE_LABELS[field]}", tuple(places), index=None, placeholder="选择一个匹配地点",
                              key=f"{template}-{field}-match-{identity}", format_func=labels.__getitem__)
        if chosen is None:
            pending = True
        else:
            hints[field] = hint.model_copy(update={"match_id": chosen})
    return pending


def request_form(template, draft, modes, mode):
    with st.container(key="trip-fields"):
        with st.container(key="route-fields"):
            origin = place_input(template, "origin", "从哪里出发", draft.origin, "地标、地址或上车点", mode,
                                 city=st.session_state.get(f"{template}-origin_city"))
            destination = place_input(template, "destination", "要去哪里", draft.destination, "地标、地址或入口", mode,
                                      city=st.session_state.get(f"{template}-destination_city"))
        with st.container(key="schedule-fields"):
            date_field, time_field = st.columns(2, gap="small")
            with date_field:
                arrival_date = st.date_input("到达日期", value=draft.arrival_date, format="YYYY-MM-DD")
            with time_field:
                arrival_time = st.time_input("你希望几点到达",
                                             value=time.fromisoformat(draft.arrival_clock) if draft.arrival_clock else None,
                                             step=60)
    with st.container(key="trip-preferences"):
        preference_field, hotel_field = st.columns(2, gap="small", vertical_alignment="bottom")
        with preference_field:
            choices = [None, *modes]
            preferred = next(iter(draft.transport.preferred_modes), None)
            preference = st.selectbox("交通偏好", choices, index=choices.index(preferred) if preferred in choices else 0,
                                      key=f"{template}-preference",
                                      format_func=lambda mode: f"{MODES.get(mode, mode)}优先" if mode else "自动")
        with hotel_field:
            visit_hotel = st.checkbox("先去酒店放行李吗", key=f"{template}-visit-hotel", value=draft.hotel is not None)
    hotel = None
    if visit_hotel:
        visit = draft.hotel or HotelVisit(purpose="drop_bags")
        with st.container(key="hotel-fields"):
            hotel_hint = place_input(template, "hotel", "酒店名称（选填）", visit.hotel, "留空由 EarlyGo 推荐", mode,
                                     city=st.session_state.get(f"{template}-destination_city") or destination.city)
        hotel = visit.model_copy(update={"hotel": hotel_hint if hotel_hint.text else None})
    planning = "planning-job" in st.session_state
    submitted = st.button("正在规划行程…" if planning else "查看出行方案", key="plan-submit",
                          type="primary", width="stretch", disabled=planning)
    manual = advanced_inputs(template, draft, modes)
    hints = {
        "origin": origin.model_copy(update={"city": manual["origin_city"] or origin.city}),
        "destination": destination.model_copy(update={"city": manual["destination_city"] or destination.city}),
        "departure_hub": hub_hint(manual["origin_hub"], manual["origin_city"], draft.departure_hub),
        "arrival_hub": hub_hint(manual["destination_hub"], manual["destination_city"], draft.arrival_hub),
    }
    pending = choose_places(template, hints)
    if not submitted:
        return None
    st.session_state["advanced-options"] = manual
    if not origin.text or not destination.text:
        st.error("请填写起点和目的地")
        return None
    if arrival_date is None or arrival_time is None:
        st.error("请选择希望到达的日期和时间")
        return None
    if pending:
        st.error("请先确认匹配到的地点")
        return None
    return PlanRequestDraft(
        **hints,
        arrival_date=arrival_date, arrival_clock=arrival_time.strftime("%H:%M"),
        transport=Transport(allowed_modes=tuple(manual["allowed"]), preferred_modes=(preference,) if preference else (),
                            allow_fallback=manual["fallback"], high_speed_only=manual["high_speed_only"]),
        hotel=hotel,
        earliest_departure=draft.earliest_departure,
    )


def plan_title(result):
    request = result.request
    if request is None:
        return
    arrival = ""
    if not result.variants:
        arrival = (f'<div class="arrival"><span>希望到达</span><strong>{request.arrive_by:%H:%M}</strong>'
                   f'<small>{request.arrive_by:%Y-%m-%d} · 北京时间</small></div>')
    st.markdown(
        f'<section class="anchor"><div><h2>{escape(request.origin.name)}<span aria-hidden="true"> → </span>'
        f'{escape(request.destination.name)}</h2></div>{arrival}</section>',
        unsafe_allow_html=True,
    )


def source_label(source):
    label = f"{PROVIDERS.get(source.provider, source.provider)} / {source.tool}"
    return f"{label} · {source.field}" if source.field else label


def web_link(url, label):
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username:
            return ""
    except ValueError:
        return ""
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(label)}</a>'


def render_node(node, cumulative, other=None):
    presentation = node.presentation
    title = "计划到达" if node.layer == "anchor" else (presentation.title if presentation else None) or node.label
    title = MODES.get(title, title)
    if node.service:
        title = f"{MODES.get(node.service.mode, node.service.mode)} · {title}"
        if other:
            departure, arrival = node.service.scheduled_departure, node.service.scheduled_arrival
            clock_format = "%H:%M" if departure.date() == arrival.date() else "%m-%d %H:%M"
            title += f" {departure:{clock_format}}–{arrival:{clock_format}}"
    segment = node.from_place.name
    if node.from_place.name != node.to_place.name:
        segment += f" → {node.to_place.name}"
    sources = dict.fromkeys("规划规则 / 缓冲配置" if other and source.tool.startswith("buffer_policy:")
                            else source_label(source) for source in node.source)
    if node.cost_source:
        sources[source_label(node.cost_source)] = None
    basis = " · 停靠时间为假设值" if presentation and presentation.duration_basis == "assumed" else ""
    start = f"{node.latest_arrival:%m-%d %H:%M}"
    deadline = f"{node.downstream_deadline:%m-%d %H:%M}"
    duration = f"{node.planned_minutes} 分钟"
    bounds = ""
    if other:
        start = time_range(node.latest_arrival, other.latest_arrival)
        deadline = time_range(node.downstream_deadline, other.downstream_deadline)
        if node.planned_minutes != other.planned_minutes:
            low, high = sorted((node.planned_minutes, other.planned_minutes))
            duration = f"{low}–{high} 分钟"
            bounds = ("稳妥取上限，紧凑取下限" if node.planned_minutes == high else "稳妥取下限，紧凑取上限")
    end = f"<small>至 {deadline}</small>" if node.layer != "anchor" else ""
    amount = node.cost_range
    cost = escape(cost_text(amount.model_copy(update={"note": None}) if amount else None))
    remarks = presentation.notes if presentation else ()
    if other:
        other_remarks = other.presentation.notes if other.presentation else ()
        extra_wait = other.planned_minutes - node.planned_minutes
        if node.layer == "wait" and node.latest_arrival == other.latest_arrival and extra_wait > 0:
            remarks = profile_text(tuple(note for note in remarks if note != WAIT_NOTE),
                                   tuple(note for note in other_remarks if note != WAIT_NOTE))
            remarks += (f"两套方案乘同一班次，到站时间相同。紧凑方案为后续行程预留的时间更少，"
                        f"可以晚些离开枢纽，因此到站后的等待多 {extra_wait} 分钟。",)
        else:
            remarks = profile_text(remarks, other_remarks)
    remarks = [note.replace("调整锚点", "调整到达时间")
               .replace("按计划到达推演", "接驳按计划到达时间安排")
               .replace("按运行预计到达时刻推演", "接驳按预计到达时间安排")
               .replace("；", "。") for note in remarks]
    if node.service and node.service.provider_forecast_arrival:
        service = node.service
        remarks.insert(0, f"计划到达 {service.scheduled_arrival:%H:%M} · 飞常准预测 {service.provider_forecast_arrival:%H:%M}")
    notes = "".join(f'<p class="stop-note">{escape(note)}</p>' for note in remarks)
    reasons = list(profile_text(node.uncertainty.reasons, other.uncertainty.reasons) if other else node.uncertainty.reasons)
    if node.uncertainty.precision == "area_estimate":
        reasons.append("地点按片区或地标估算，最后一公里请确认具体入口。")
    if amount and amount.note and amount.note not in reasons:
        reasons.append(amount.note)
    if amount is None:
        reasons.append("本段费用缺少可核实的来源，已知小计未计入该段。")
    badges = []
    if node.status == "conditional" or node.uncertainty.flags or node.uncertainty.precision == "area_estimate":
        badges.append('<span class="status conditional">有条件</span>')
    if amount is None:
        badges.append('<span class="status unverified">未核实</span>')
    details = ""
    if badges:
        if not reasons:
            reasons = list(node.uncertainty.flags) or ["上游信息仍待确认。"]
        reason_list = "".join(f"<li>{escape(reason)}</li>" for reason in dict.fromkeys(reasons))
        first_evidence, other_evidence = node.evidence, other.evidence if other else node.evidence
        evidence = "".join(f'<li>{entry}</li>' for entry in profile_text(
            tuple(f'{web_link(hit.source_url, hit.title)} · {escape(hit.snippet)}' for hit in first_evidence),
            tuple(f'{web_link(hit.source_url, hit.title)} · {escape(hit.snippet)}' for hit in other_evidence),
        ))
        details = (f'<details class="stop-reasons"><summary>查看原因</summary>'
                   f'<ul>{reason_list}{evidence}</ul></details>')
    link = web_link(node.deep_link, "查询来源")
    source_list = "".join(f"<li>{escape(label)}</li>" for label in sources)
    provenance = (f'<details class="stop-source"><summary aria-label="查看数据来源" title="查看数据来源">'
                  f'<span aria-hidden="true">!</span></summary><div class="stop-source-popup">'
                  f'<strong>数据来源</strong><ul>{source_list}</ul>{link}</div></details>') if sources or link else ""
    supplemental = f'<div class="stop-meta">{provenance}{"".join(badges)}{details}</div>' if provenance or details else ""
    duration_hint = f'<span class="duration-bounds">{bounds}</span>' if bounds else ""
    duration_line = (f'<p class="stop-duration"><b>{duration}</b>{basis}{duration_hint}</p>'
                     if node.layer != "anchor" else "")
    segment_cost = f'<span>单段 <b>{cost}</b></span>' if node.layer != "anchor" else ""
    return (f'<article class="stop" data-layer="{node.layer}"><time>{start}{end}</time>'
            f'<div class="stop-body"><strong>{escape(title)}</strong><p class="stop-route">{escape(segment)}</p>'
            f'{duration_line}<div class="cost-line">{segment_cost}'
            f'<span>累计 <b>{escape(accumulated_text(cumulative))}</b></span></div>'
            f'{supplemental}{notes}</div></article>')


def departure_clock(stamp, label):
    clock = (f'<time datetime="{stamp.isoformat()}"><strong>{stamp:%H:%M}</strong>'
             f'<small>{stamp:%m-%d}</small></time>') if stamp else "<strong>未核实</strong>"
    return f'<div class="departure-clock"><span>{label}</span>{clock}</div>'


def timeline(variant, label, other=None):
    nodes = variant.nodes if variant else ()
    service = next((node.service.number for node in nodes if node.service), "")
    service_badge = f'<span class="service-code">{escape(service)}</span>' if service else ""
    total = (f'<div class="profile-fare"><span>行程费用</span>'
             f'<b>{escape(accumulated_text(nodes[-1].accumulated_cost))}</b></div>') if nodes else ""
    if other:
        heading = (departure_clock(variant.latest_departure, "稳妥不晚于") +
                   departure_clock(other.latest_departure, "紧凑不晚于"))
        timeline_body = "".join(render_node(node, cumulative, match)
                                for (node, cumulative), match in zip(departure_order(nodes), reversed(other.nodes), strict=True))
    else:
        heading = departure_clock(variant.latest_departure if variant else None, "最晚出发")
        timeline_body = "".join(render_node(node, cumulative) for node, cumulative in departure_order(nodes))
    if variant is None:
        timeline_body = '<p class="plan-empty">此行程没有对应方案</p>'
    card_class = "plan-card is-merged" if other else "plan-card"
    st.markdown(
        f'<section class="{card_class}" aria-label="{label}"><header class="profile">'
        f'<div class="profile-type"><h3>{label}</h3>{service_badge}</div>'
        f'<div class="profile-main"><div class="departure">{heading}</div>{total}</div></header>'
        f'<div class="route-timeline">{timeline_body}</div></section>',
        unsafe_allow_html=True,
    )


def show_comparison(result, key):
    groups = {}
    choices = {}
    rows = []
    for variant in result.variants:
        hotel = next((node.hotel.place for node in variant.nodes if node.hotel), None)
        service, connector = arrival_transfer(variant)
        option = itinerary_key(variant)
        groups.setdefault(option, {})[variant.profile] = variant
        transfer = connector.label.split(" / ") if connector else []
        if transfer:
            transfer[0] = MODES.get(transfer[0], transfer[0])
        choices[option] = " · ".join(filter(None, (MODES.get(variant.mode, variant.mode),
                                    service.destination.name if service else None,
                                    transfer[0] if transfer else None, hotel.name if hotel else None)))
        if service and connector:
            flags = connector.uncertainty.flags
            status = "运营窗口未核实" if "operating_window_unverified" in flags else "有条件" if connector.status == "conditional" else "已核实"
            rows.append({"到达枢纽": service.destination.name, "车次或航班": service.number,
                         "接驳": " / ".join(transfer), "接驳耗时": f"{connector.planned_minutes} 分钟",
                         "接驳状态": status,
                         "方案": "稳妥" if variant.profile == "conservative" else "紧凑",
                         "最晚出发": f"{variant.latest_departure:%m-%d %H:%M}",
                         "累计费用": accumulated_text(variant.nodes[-1].accumulated_cost)})
    merged = {option for option, pair in groups.items() if can_merge(pair.get("conservative"), pair.get("compact"))}
    with st.container(key="result-toolbar"):
        summary, selector = st.columns([1.15, 1], gap="medium", vertical_alignment="center")
        with summary:
            show_plan_status(result, sum(1 if option in merged else len(pair) for option, pair in groups.items()))
        with selector:
            selected = st.selectbox("对比行程", tuple(groups), key=f"comparison-{key}", format_func=choices.__getitem__)
    if sum(option[2] is not None for option in groups) > 1 and rows:
        with st.container(key="hub-options"):
            with st.expander("到达枢纽与接驳对比"):
                st.dataframe(rows, hide_index=True, width="stretch")
    pair = groups[selected]
    if selected in merged:
        timeline(pair["conservative"], "行程方案", pair["compact"])
        return
    if len(pair) == 1:
        profile, variant = next(iter(pair.items()))
        timeline(variant, "稳妥方案" if profile == "conservative" else "紧凑方案")
        return
    arrival_comparison = rail_arrival_comparison(pair["conservative"], pair["compact"])
    if arrival_comparison:
        st.caption(arrival_comparison)
    with st.container(key="plan-pair"):
        for column, (profile, label) in zip(st.columns(2, gap="medium"),
                                            (("conservative", "稳妥方案"), ("compact", "紧凑方案"))):
            with column:
                timeline(pair.get(profile), label)


def show_plan_status(result, plan_count=0):
    label = STATUSES[result.status]
    if result.status == "unavailable" and "请求超时" in result.issues:
        label = "查询超时，方案待核实"
    elif result.status == "unavailable" and any(issue.startswith("地点查询未完成") for issue in result.issues):
        label = "地点数据暂不可用"
    st.markdown(f'<div class="plan-state" data-status="{result.status}"><strong>{label}</strong>'
                f'<span>{plan_count} 个方案</span></div>', unsafe_allow_html=True)
    if result.status == "partial" and result.issues:
        with st.expander(f"查看 {len(result.issues)} 项待核实信息"):
            plan_issues(result.issues)
    else:
        plan_issues(result.issues)


def plan_issues(issues):
    for issue in issues:
        st.caption("部分环节缺少适用证据，可展开对应节点查看原因。" if issue == "RAG: no_evidence" else issue)


def reset_trip_form():
    for key in ("advanced-options", "detected-options", "plan", "saved-plan", "place-choices", "plan-error"):
        st.session_state.pop(key, None)


def apply_transport_template(modes):
    _, preferred, allowed = TRANSPORT_TEMPLATES[st.session_state["transport-template"]]
    st.session_state["custom-preference"] = preferred if preferred in modes else None
    st.session_state["custom-allowed"] = [mode for mode in allowed if mode in modes]
    st.session_state.pop("detected-options", None)
    st.session_state.pop("plan", None)


def render_header(mode=None, recorded_at=None):
    indicator = ""
    if mode:
        label = "录制回放" if mode == "cache" else "实时数据"
        stamp = (f'<span class="recorded">录制于 {escape(recorded_at[:16].replace("T", " "))}</span>'
                 if mode == "cache" and recorded_at else "")
        indicator = f'<div class="header-meta"><span class="data-mode">{label}</span>{stamp}</div>'
    st.markdown(f'<header class="masthead"><div class="brand"><span class="brand-mark" aria-hidden="true">{BRAND_MARK_SVG}</span>'
                '<div><h1>EarlyGo</h1><p>提前出行规划智能助手</p></div></div>'
                f'{indicator}</header>', unsafe_allow_html=True)


def planning_form(metadata, examples):
    with st.container(key="trip-input"):
        fields = st.container(key="trip-core")
        with st.container(key="trip-presets"):
            selected = None
            replay_field, template_field = st.columns(2, gap="small") if examples else (None, st.container())
            if examples:
                with replay_field:
                    selected = st.selectbox("回放样例", [None, *examples], key="replay-trip",
                                            format_func=lambda name: EXAMPLES.get(name, name) if name else "不载入样例",
                                            on_change=reset_trip_form)
            if selected is None:
                with template_field:
                    st.selectbox("交通模板", list(TRANSPORT_TEMPLATES), key="transport-template",
                                 format_func=lambda name: TRANSPORT_TEMPLATES[name][0],
                                 on_change=apply_transport_template, args=(metadata["modes"],))
        draft = PlanRequestDraft.model_validate(examples.get(selected, {}))
        with fields:
            return selected, request_form(selected or "custom", draft, metadata["modes"], metadata["data_mode"])


def finish_planning(plan_key, completion):
    st.session_state.pop("planning-job", None)
    try:
        result = PlanResult.model_validate(completion.get("plan"))
    except ValidationError:
        st.session_state["plan-error"] = "规划请求未完成，请检查输入及本地接口状态后重试。"
    else:
        stored = (plan_key, result)
        st.session_state["plan"] = stored
        if result.variants:
            st.session_state["saved-plan"] = stored
        st.session_state["detected-options"] = (result.request, result.planning_options)
        if result.place_choices:
            st.session_state.setdefault("place-choices", {}).update({choice.field: choice for choice in result.place_choices})
    st.rerun()


def main():
    st.set_page_config(page_title="EarlyGo", page_icon=str(BRAND_MARK), layout="wide")
    styles = Path(__file__).with_name("style.css").read_text(encoding="utf-8")
    st.markdown(f"<style>{styles}</style>", unsafe_allow_html=True)
    with st.container(key="scene-background"):
        st.markdown(
            '<picture class="scene-photo">'
            '<source media="(max-width: 768px)" srcset="app/static/rail-dawn-mobile.jpg">'
            '<img src="app/static/rail-dawn.jpg" alt="" fetchpriority="high">'
            '</picture>',
            unsafe_allow_html=True,
        )
    try:
        metadata = httpx.get(f"{API}/examples", timeout=4, trust_env=False).raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        render_header()
        st.error("连接不到本地规划接口，请确认 FastAPI 已启动。")
        return
    mode = metadata["data_mode"]
    examples = metadata["requests"] if mode == "cache" else {}
    first_visit = "intro-played" not in st.session_state
    if first_visit:
        st.markdown('<span class="intro-marker intro-pending" aria-hidden="true"></span>', unsafe_allow_html=True)
    render_header(mode, metadata["recorded_at"])
    job = st.session_state.get("planning-job")
    saved = st.session_state.get("saved-plan")
    with st.container(key="planner-stage"):
        st.markdown('<div class="travel-copy"><h2>每时每刻，准时到达</h2></div>',
                    unsafe_allow_html=True)
        selected, request = planning_form(metadata, examples)
        plan_key = (mode, selected)
        if job:
            st.button("还没想好", key="cancel-plan", on_click=st.session_state.pop, args=("planning-job", None))
        elif saved and saved[0] == plan_key:
            st.button("返回查看出行方案", key="reopen-plan", on_click=st.session_state.__setitem__, args=("plan", saved))
    if first_visit:
        st.session_state["intro-played"] = True
        st.html(Path(__file__).with_name("intro.html"), unsafe_allow_javascript=True)
    if request is not None and not job:
        st.session_state.pop("plan", None)
        st.session_state.pop("plan-error", None)
        st.session_state["planning-job"] = {"id": uuid4().hex, "request": request.model_dump(mode="json")}
        st.rerun()
    completion = PLAN_REQUEST(key="plan-request", data={"job": job, "endpoint": browser_endpoint("/plan")},
                              on_complete_change=lambda: None).complete
    if job and completion and completion.get("id") == job["id"]:
        finish_planning(plan_key, completion)
    if error := st.session_state.get("plan-error"):
        st.error(error)
    stored = st.session_state.get("plan")
    if stored is not None and stored[0] == plan_key:
        result = stored[1]
        with st.container(key="trip-results"):
            if result.variants:
                st.button("← 返回修改行程", key="return-to-form", on_click=st.session_state.pop, args=("plan", None))
            plan_title(result)
            if result.variants:
                show_comparison(result, plan_key)
            else:
                show_plan_status(result)
    st.markdown(
        '<footer class="mobile-credit"><div class="credit-lockup">'
        f'<span aria-hidden="true">{BRAND_MARK_SVG}</span>'
        '<span class="credit-byline" lang="en">Created By Meokoe</span>'
        '</div></footer>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
