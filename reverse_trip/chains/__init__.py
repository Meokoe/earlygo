import asyncio
import os
import re
from datetime import datetime, time, timedelta
from difflib import SequenceMatcher
from unicodedata import normalize as unicode_normalize

from langchain_openai import ChatOpenAI

from reverse_trip.models import PlaceChoice, PlanRequest, PlanRequestDraft, Transport
from reverse_trip.tools.maps import ResolveArgs, distance_m


class InputNeeded(ValueError):
    pass


class PlaceChoicesNeeded(InputNeeded):
    def __init__(self, choices):
        self.choices = choices
        queries = "、".join(dict.fromkeys(f"「{choice.query}」" for choice in choices))
        super().__init__(f"请确认 {queries} 对应的具体地点")


def place_name_key(name):
    return re.sub(r"[\W_]+", "", unicode_normalize("NFKC", name).casefold())


def matching_places(query, candidates):
    names = {}
    for place in {item.id: item for item in candidates}.values():
        key = (place_name_key(place.name), place.city, place.district, place.coordinates)
        names.setdefault(key, place)

    query = place_name_key(query)
    exact = [place for (name, *_), place in names.items() if name == query]
    qualified = []
    for place in names.values():
        base = place_name_key(unicode_normalize("NFKC", place.name).partition("(")[0])
        if base == query or (len(query) >= 3 and base.endswith(query)):
            qualified.append(place)
    if exact:
        alternatives = [place for place in qualified if all(
            place.city != known.city or distance_m(place.coordinates, known.coordinates) > 500 for known in exact)]
        return [*exact, *alternatives]
    if qualified:
        return qualified
    if len(query) >= 3:
        similar = [place for (name, *_), place in names.items()
                   if name.startswith(query) or name.endswith(query) or SequenceMatcher(None, query, name).ratio() >= 0.8]
        if similar:
            return similar
    top = list(names.values())[:3]
    return top if len({place.city for place in top}) > 1 else top[:1]


def llm():
    return ChatOpenAI(model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), temperature=0, timeout=12, max_retries=0)


async def parse_intent(message, settings, now):
    if not settings.openai_key:
        raise InputNeeded("自然语言解析需要 OPENAI_API_KEY，也可以使用 --request 输入结构化请求")
    parser = llm().with_structured_output(PlanRequestDraft, method="function_calling")
    instructions = (
        f"仅提取用户明确给出的行程信息。当前当地时间 {now.isoformat()}。"
        f"可用方式和别名 {settings.aliases}。不补写未给出的日期、地点或班次。"
        "用户说先去酒店时写入 hotel 对象，未指定入住日期则保留为空。"
        "exact 只用于明确入口、院区或上车点。match_id 留空。arrival_clock 使用 HH:MM。"
    )
    for attempt in range(2):
        try:
            return await parser.ainvoke([("system", instructions), ("human", message)])
        except Exception:
            if attempt == 0:
                instructions += " 请修正字段格式并返回有效的结构化对象。"
    raise InputNeeded("无法完成结构化解析，请核对输入或模型配置")


async def normalize(draft, settings, resolve, now):
    if isinstance(draft, PlanRequest):
        anchor = draft.arrive_by.astimezone(settings.zone)
        check_anchor(anchor, draft.earliest_departure, now)
        return draft.model_copy(update={"arrive_by": anchor, "transport": normalize_transport(draft.transport, settings)})
    if not draft.origin or not draft.destination or not draft.arrival_clock:
        raise InputNeeded("请给出起点、目的地和期望到达时刻")
    # Exact recorded examples must reuse the location that their recorded routes were queried from.
    recorded_example = settings.replay is not None and any(
        draft == PlanRequestDraft.model_validate(example) for example in settings.replay.examples.values())

    async def find(hint, field):
        if hint is None:
            return None
        result = await resolve(ResolveArgs(place=hint))
        if result.status == "unavailable":
            detail = "；".join(result.issues) or "地点数据源不可用"
            raise RuntimeError(f"地点查询未完成（{hint.text}）：{detail}")
        if not result.data:
            raise InputNeeded(f"找不到地点 {hint.text}，请补充城市或入口")
        candidates = result.data
        if hint.city:
            city = hint.city.strip().removesuffix("市")
            candidates = [item for item in candidates if city in (item.city.removesuffix("市"), item.city_code,
                                                                  (item.district or "").removesuffix("市"))]
            if not candidates:
                raise InputNeeded(f"在 {hint.city} 找不到 {hint.text}，请检查地点或城市")
        if recorded_example:
            return next((item for item in candidates if item.name == hint.text), candidates[0])
        matches = matching_places(hint.text, candidates)
        if hint.match_id:
            selected = next((item for item in candidates if item.id == hint.match_id), None)
            if selected:
                return selected
        if len(matches) > 1 or hint.match_id:
            return PlaceChoice(field=field, query=hint.text, city=hint.city, candidates=tuple(matches[:5]))
        return matches[0]

    async def find_pair(*fields):
        places = await asyncio.gather(*(find(getattr(draft, field), field) for field in fields))
        choices = tuple(place for place in places if isinstance(place, PlaceChoice))
        if choices:
            raise PlaceChoicesNeeded(choices)
        return places

    origin, destination = await find_pair("origin", "destination")
    modes = normalize_transport(draft.transport, settings)
    day = draft.arrival_date
    if day is None and draft.relative_day:
        day = now.date() + timedelta(days=("today", "tomorrow", "day_after_tomorrow").index(draft.relative_day))
    scheduled = any(settings.modes[mode]["kind"] == "scheduled" for mode in modes.preferred_modes)
    if day is None and (origin.city != destination.city or scheduled):
        raise InputNeeded("按班次推演需要到达日期")
    try:
        clock = time.fromisoformat(draft.arrival_clock)
        if clock.tzinfo is not None:
            raise ValueError
    except ValueError:
        raise InputNeeded("到达钟点格式应为 HH:MM") from None
    anchor = datetime.combine(day or now.date(), clock, settings.zone)
    check_anchor(anchor, draft.earliest_departure, now)
    first, last = await find_pair("departure_hub", "arrival_hub")
    return PlanRequest(origin=origin, destination=destination, arrive_by=anchor, transport=modes,
                       earliest_departure=draft.earliest_departure, hotel=draft.hotel,
                       departure_hub=first, arrival_hub=last)


def normalize_transport(transport, settings):
    preferred = (("rail",) if transport.high_speed_only else
                 tuple(dict.fromkeys(map(settings.normalize_mode, transport.preferred_modes))))
    modes = Transport(allowed_modes=tuple(dict.fromkeys(map(settings.normalize_mode, transport.allowed_modes))),
                      preferred_modes=preferred,
                      allow_fallback=transport.allow_fallback, high_speed_only=transport.high_speed_only)
    if modes.allowed_modes and not modes.high_speed_only and set(modes.preferred_modes) - set(modes.allowed_modes):
        raise InputNeeded("优先方式需要包含在允许的交通方式内")
    return modes


def check_anchor(anchor, earliest_departure, now):
    if anchor <= now or (earliest_departure and earliest_departure >= anchor):
        raise InputNeeded("到达时刻须晚于当前时间和最早出发限制")
