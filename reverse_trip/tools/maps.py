import asyncio
import re
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import ceil, cos, hypot, radians
from typing import Literal
from urllib.parse import urlencode

import httpx
from pydantic import AwareDatetime, Field

from reverse_trip.engine import FREE
from reverse_trip.models import Coordinates, HotelCandidate, Model, Money, Place, PlaceHint, RouteOption, Source, ToolResult
from reverse_trip.services.mcp import ProviderError, choose_link
from reverse_trip.services.replay import snapshot_time


TAXI_ESTIMATE_NOTE = "出租车路线估算，不含网约车动态调价和叫车等待"


def map_search(name):
    return "https://uri.amap.com/search?" + urlencode({"keyword": name, "callnative": 0})


def coordinate_text(point):
    return ",".join(f"{part:.6f}" for part in point)


def source(provider, name, url, record=None, day=None, field=None):
    return Source(provider=provider, tool=name, retrieved_at=snapshot_time.get() or datetime.now(UTC), service_date=day,
                  record_id=record, url=url, field=field)


def text(value):
    return value.strip() if isinstance(value, str) else ""


def distance_m(first, second):
    lon, lat = map(float, first.split(","))
    other_lon, other_lat = map(float, second.split(","))
    return round(111_195 * hypot(other_lat - lat, (other_lon - lon) * cos(radians((lat + other_lat) / 2))))


def decimal(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount >= 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def amount(value, basis="fare"):
    value = decimal(value)
    return Money(low=value, high=value, basis=basis) if value is not None else None


def records(payload, *keys):
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in keys:
            child = payload.get(key)
            if isinstance(child, (dict, list)):
                return records(child, *keys)
    return []


class ResolveArgs(Model):
    place: PlaceHint


class PlaceSuggestion(Model):
    name: str
    id: str | None = None
    city: str | None = None
    district: str | None = None
    address: str | None = None
    coordinates: Coordinates | None = None

    @classmethod
    def from_poi(cls, row, city=None):
        location = text(row.get("location"))
        coords = tuple(map(float, location.split(","))) if re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", location) else None
        return cls(name=text(row.get("name")), id=text(row.get("id")) or None,
                   city=text(row.get("cityname")) or text(row.get("city")) or city,
                   district=text(row.get("district")) or text(row.get("adname")) or None,
                   address=text(row.get("address")) or None, coordinates=coords)


class MapPick(Model):
    coordinates: Coordinates
    system: Literal["amap", "gps"] = "amap"
    exact: bool = True


def recorded_pois(replay):
    tools = {"mcp:amap:maps_text_search": "maps_text_search", "web:amap:place/text": "web_poi_text_v5",
             "web:amap:place/around": "web_poi_around_v5", "mcp:amap:maps_around_search": "maps_around_search"}
    for response in replay.responses.values():
        endpoint = response["endpoint"]
        if endpoint not in tools:
            continue
        city = response.get("city")
        for row in records(response.get("data"), "pois", "data", "results"):
            if text(row.get("name")):
                yield tools[endpoint], row, city


def is_lodging(row):
    return any(code.startswith("10") for code in text(row.get("typecode")).split("|"))


def cached_suggestions(replay, keyword, city, hotel):
    matches = {}
    if not hotel:
        for sample in replay.examples.values():
            for field in ("origin", "destination", "departure_hub", "arrival_hub"):
                if hint := sample.get(field):
                    name, area = hint["text"], hint.get("city")
                    matches[name] = PlaceSuggestion(name=name, city=area)
    for _, row, area in recorded_pois(replay):
        if hotel and not is_lodging(row):
            continue
        match = PlaceSuggestion.from_poi(row, area)
        key = match.id or match.name
        if match.name in matches and not matches[match.name].id and match.id:
            matches[match.name] = matches[match.name].model_copy(update={"address": match.address})
            continue
        if key not in matches or (match.city and not matches[key].city):
            matches[key] = match
    matches = [match for match in matches.values()
               if keyword.casefold() in f"{match.name} {match.city or ''} {match.district or ''} {match.address or ''}".casefold()
               and (not city or city in (match.city, match.district))]
    matches.sort(key=lambda match: (match.name != keyword, not match.name.startswith(keyword)))
    return matches[:6]


class LocalArgs(Model):
    origin: Place
    destination: Place
    mode_ids: tuple[str, ...]
    arrive_by: AwareDatetime


class HotelArgs(Model):
    near: Place
    hotel: PlaceHint | None = None
    radius_m: int = Field(default=5000, ge=100, le=25000)
    limit: int = Field(default=3, ge=1, le=10)


class Maps:
    def __init__(self, clients, settings, *, http=None):
        self.clients = clients
        self.settings = settings
        self.http = http

    async def web_data(self, endpoint, params, *, version="v5"):
        if self.settings.replay is not None:
            return self.settings.replay.response(f"web:amap:{endpoint}", params)
        if not self.settings.amap_key:
            raise ProviderError("amap", "auth_required")
        async with self.clients.limits["amap"]:
            for attempt in range(2):
                if self.clients.calls >= self.settings.config["max_calls"]:
                    raise ProviderError("amap", "call_budget_exhausted")
                self.clients.calls += 1
                try:
                    async with (nullcontext(self.http) if self.http is not None else
                                httpx.AsyncClient(timeout=8, trust_env=self.settings.use_cn_proxy)) as client:
                        result = await client.get(f"https://restapi.amap.com/{version}/{endpoint}", params={
                            "key": self.settings.amap_key, **params})
                        result.raise_for_status()
                        data = result.json()
                except (httpx.HTTPError, ValueError) as exc:
                    raise ProviderError("amap", type(exc).__name__) from None
                if data.get("status") == "1":
                    return data
                code = str(data.get("infocode", "upstream_query_failed"))
                code = code if code.isdecimal() else "upstream_query_failed"
                if attempt or code not in {"10004", "10016", "10020", "10021"}:
                    raise ProviderError("amap", code)
                await asyncio.sleep(1)

    async def web_route(self, endpoint, origin, destination, params):
        data = await self.web_data(f"direction/{endpoint}", {"origin": origin.coordinates,
                                  "destination": destination.coordinates, "show_fields": "cost", **params})
        return data.get("route") or {}

    async def transit_web(self, origin, destination, strategy):
        return await self.web_route("transit/integrated", origin, destination, {
            "city1": origin.city_code, "city2": destination.city_code, "strategy": strategy,
        })

    def place(self, row, hint, src):
        coords = text(row.get("location"))
        city = text(row.get("cityname")) or text(row.get("city")) or hint.city or ""
        city_code = text(row.get("citycode")) or text(row.get("adcode"))
        if not city:
            city = text(row.get("province")) or text(row.get("pname"))
        if not city or not city_code or not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", coords):
            return None
        name = text(row.get("name")) or text(row.get("formatted_address")) or hint.text
        district = text(row.get("adname")) or text(row.get("district")) or None
        address = text(row.get("address")) or text(row.get("formatted_address")) or None
        return Place(id=text(row.get("id")) or f"amap:{city_code}:{coords}", name=name, city=city,
                     city_code=city_code, coordinates=coords, timezone=self.settings.zone.key, district=district, address=address,
                     precision="exact" if hint.exact else "area_estimate", source=src)

    async def resolve(self, place):
        link = map_search(place.text)
        replay = self.settings.replay is not None
        if place.coordinates is not None:
            try:
                point = await self.place_at(place.coordinates, exact=place.exact)
            except ProviderError as exc:
                return ToolResult(status="unavailable", deep_link=link, issues=(str(exc),))
            return ToolResult(status="ok", data=[point], source=point.source, deep_link=link, link_kind="search_fallback")
        if replay and place.match_id:
            for name, row, city in recorded_pois(self.settings.replay):
                if row.get("id") != place.match_id:
                    continue
                src = source("amap", name, link, record=place.match_id)
                venue = self.place(row, place.model_copy(update={"city": place.city or city}), src)
                if venue:
                    return ToolResult(status="ok", data=[venue], source=src, deep_link=link, link_kind="search_fallback")
        if not replay and place.match_id and re.fullmatch(r"[A-Za-z0-9_-]+", place.match_id):
            try:
                raw = await self.web_data("place/detail", {"id": place.match_id})
            except ProviderError:
                pass
            else:
                src = source("amap", "web_poi_detail_v5", link, record=place.match_id)
                venue = next((found for row in records(raw, "pois") if row.get("id") == place.match_id
                              and (found := self.place(row, place, src))), None)
                if venue:
                    return ToolResult(status="ok", data=[venue], source=src, deep_link=link, link_kind="search_fallback")
        structured = not replay and re.search(r"(?:市|区|县|镇|乡|街道).+村$|\d+号$", place.text)
        lookups = ("geo", "text") if structured else ("text", "geo")
        issues = []
        src = None
        for lookup in lookups:
            for web in ((False,) if replay else (True, False)):
                try:
                    name, raw = await self.place_lookup(place, lookup, web)
                except ProviderError as exc:
                    issues.append(str(exc))
                    if replay:
                        break
                    continue
                src = source("amap", name, link)
                key = "geocodes" if lookup == "geo" else "pois"
                venues = [found for row in records(raw, key, "data", "results")
                          if (found := self.place(row, place, src))]
                if structured:
                    venues = [found for found in venues if found.name.endswith(place.text)]
                if venues:
                    return ToolResult(status="ok", data=venues[:8], source=src,
                                      deep_link=link, link_kind="search_fallback")
                # A successful empty response can proceed to the other lookup type.
                break
            if replay and issues:
                break
        return ToolResult(status="unavailable" if issues else "empty", source=src, deep_link=link,
                          link_kind="search_fallback", issues=tuple(dict.fromkeys(issues)))

    async def place_at(self, point, *, system="amap", exact=True):
        coordinates = coordinate_text(point)
        if system == "gps":
            converted = await self.web_data("assistant/coordinate/convert", {"locations": coordinates, "coordsys": "gps"}, version="v3")
            coordinates = text(converted.get("locations"))
            if not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", coordinates):
                raise ProviderError("amap", "coordinate_conversion_failed")
            coordinates = coordinate_text(map(float, coordinates.split(",")))
        data = await self.web_data("geocode/regeo", {"location": coordinates}, version="v3")
        geocode = data.get("regeocode") or {}
        parts = geocode.get("addressComponent") or {}
        address = text(geocode.get("formatted_address"))
        city = text(parts.get("city")) or text(parts.get("province"))
        city_code = text(parts.get("citycode")) or text(parts.get("adcode"))
        if not address or not city or not city_code:
            raise ProviderError("amap", "address_unavailable")
        return Place(id=f"amap:{city_code}:{coordinates}", name=address, city=city, city_code=city_code,
                     district=text(parts.get("district")) or None, address=address, coordinates=coordinates,
                     timezone=self.settings.zone.key, precision="exact" if exact else "area_estimate",
                     source=source("amap", "web_geocode_regeo_v3", map_search(address)))

    async def static_map(self, point, zoom):
        async with httpx.AsyncClient(timeout=8, trust_env=self.settings.use_cn_proxy) as client:
            try:
                response = await client.get("https://restapi.amap.com/v3/staticmap", params={
                    "key": self.settings.amap_key, "location": coordinate_text(point),
                    "zoom": zoom, "size": "1024*768", "scale": 1,
                })
                response.raise_for_status()
            except httpx.HTTPError:
                raise ProviderError("amap", "map_unavailable") from None
        media_type = response.headers.get("content-type", "").split(";", 1)[0]
        if media_type not in ("image/png", "image/jpeg"):
            raise ProviderError("amap", "map_unavailable")
        return response.content, media_type

    async def place_lookup(self, place, lookup, web):
        city = {"city": place.city} if place.city else {}
        if lookup == "geo":
            params = {"address": place.text, **city}
            if web:
                return "web_geocode_v3", await self.web_data("geocode/geo", params, version="v3")
            return "maps_geo", await self.clients.call("amap", "maps_geo", params)
        params = {"keywords": place.text}
        if web:
            if place.city:
                params.update(region=place.city, city_limit="true")
            return "web_poi_text_v5", await self.web_data("place/text", params)
        return "maps_text_search", await self.clients.call("amap", "maps_text_search", {**params, **city})

    async def suggest(self, keyword, city=None, *, hotel=False):
        if hotel:
            return await self.search_suggestions(keyword, city, hotel=True)
        params = {"keywords": keyword, "datatype": "poi"}
        if city:
            params.update(city=city, citylimit="true")
        try:
            raw = await self.web_data("assistant/inputtips", params, version="v3")
        except ProviderError:
            return await self.search_suggestions(keyword, city)
        matches = self.suggestion_matches(raw, "tips", city)
        return matches or await self.search_suggestions(keyword, city)

    async def search_suggestions(self, keyword, city, *, hotel=False):
        params = {"keywords": keyword, "page_size": 6}
        if hotel:
            params["types"] = "100000"
        if city:
            params.update(region=city, city_limit="true")
        raw = await self.web_data("place/text", params)
        return self.suggestion_matches(raw, "pois", city)

    @staticmethod
    def suggestion_matches(raw, key, city):
        matches = {}
        for row in records(raw, key):
            if text(row.get("name")):
                match = PlaceSuggestion.from_poi(row, city)
                matches.setdefault(match.id or (match.name, match.district, match.address), match)
        return list(matches.values())[:6]

    async def nearby_rail_stations(self, place, radius_m):
        raw = await self.web_data("place/around", {"location": place.coordinates, "radius": radius_m,
                                  "keywords": "火车站", "types": "150200", "page_size": 25, "sortrule": "distance"})
        src = source("amap", "web_poi_around_v5", map_search(f"{place.name}附近火车站"))
        hint = PlaceHint(text="火车站", exact=True)
        return [station for row in records(raw, "pois") if "150200" in text(row.get("typecode")).split("|")
                and (station := self.place(row, hint, src)) and text(row.get("name"))]

    async def hotels(self, near, hotel=None, radius_m=5000, limit=3):
        link = map_search(hotel.text if hotel else f"{near.name}附近酒店")
        if hotel:
            if self.settings.replay is not None and not hotel.match_id:
                identity = next((row.get("id") for _, row, _ in recorded_pois(self.settings.replay)
                                 if row["name"] == hotel.text and is_lodging(row) and row.get("id")), None)
                hotel = hotel.model_copy(update={"match_id": identity})
            result = await self.resolve(hotel.model_copy(update={"city": hotel.city or near.city}))
            if not result.data:
                return result
            place = result.data[0]
            detail = {}
            if not place.id.startswith("amap:"):
                try:
                    data = await self.clients.call("amap", "maps_search_detail", {"id": place.id})
                    detail = next(iter(records(data, "pois", "data", "results")), {})
                    if detail:
                        place = place.model_copy(update={"source": source("amap", "maps_search_detail", link, place.id)})
                except ProviderError:
                    pass
            candidates = [hotel_record(near, place, detail)]
            return result.model_copy(update={"data": candidates})
        candidates, issues = [], []
        src = None
        try:
            name = "maps_around_search"
            raw = await self.clients.call("amap", name, {"keywords": "酒店", "location": near.coordinates,
                                                         "radius": str(radius_m)})
            src = source("amap", name, link)
            candidates = self.hotel_candidates(near, raw, src)
        except ProviderError as exc:
            issues.append(str(exc))
        if not candidates:
            # The MCP POI projection can omit coordinates and business metadata. Query the same provider's full POIs.
            try:
                raw = await self.web_data("place/around", {"keywords": "酒店", "types": "100000",
                                          "location": near.coordinates, "radius": radius_m,
                                          "page_size": limit, "show_fields": "business"})
                src = source("amap", "web_poi_around_v5", link)
                candidates = self.hotel_candidates(near, raw, src)
                issues = []
            except ProviderError as exc:
                issues.append(str(exc))
        status = "ok" if candidates else "unavailable" if issues else "empty"
        return ToolResult(status=status, data=candidates[:limit], source=src, deep_link=link,
                          link_kind="search_fallback", issues=tuple(issues))

    def hotel_candidates(self, near, payload, src):
        hint = PlaceHint(text="酒店", city=near.city, exact=True)
        return [hotel_record(near, place, row) for row in records(payload, "pois", "data", "results")
                if (place := self.place(row, hint, src))]

    async def routes(self, origin, destination, mode_ids, arrive_by):
        link = map_search(destination.name)
        params = {"origin": origin.coordinates, "destination": destination.coordinates}
        transit_modes = [mode for mode in ("bus", "metro") if mode in mode_ids]
        calls = {mode: self.transit_web(origin, destination, 5 if mode == "bus" else 7) for mode in transit_modes}
        if "walk" in mode_ids:
            # Existing recordings store the MCP walking response.
            calls["walk"] = (self.clients.call("amap", "maps_direction_walking", params)
                             if self.settings.replay is not None else self.web_route("walking", origin, destination, {}))
        if "taxi" in mode_ids:
            calls["taxi"] = self.web_route("driving", origin, destination, {"strategy": 32})
            if not transit_modes:
                calls["taxi_fare"] = self.transit_web(origin, destination, 0)
        responses = dict(zip(calls, await asyncio.gather(*calls.values(), return_exceptions=True)))
        routes, issues = [], []
        for mode, raw in responses.items():
            if isinstance(raw, ProviderError):
                issues.append(f"{mode}: {raw}")
                continue
            if isinstance(raw, Exception):
                raise raw
            if mode in transit_modes:
                src = source("amap", "web_transit_v5", link)
                for index, row in enumerate(records(raw, "transits")):
                    route = transit_option(row, origin, destination, mode_ids, src, link, index)
                    if route and route.mode == mode:
                        routes.append(route)
            elif mode == "walk":
                root = raw.get("route", raw) if isinstance(raw, dict) else {}
                row = next(iter(records(root, "paths")), {})
                if (duration := route_seconds(row)) is not None:
                    tool = "web_walking_v5" if self.settings.replay is None else "maps_direction_walking"
                    field = "duration" if row.get("duration") is not None else "cost.duration"
                    src = source("amap", tool, link, field=f"route.paths[0].{field}")
                    routes.append(RouteOption(mode=mode, modes=(mode,), origin=origin, destination=destination,
                                              duration_min=ceil(duration / 60), provider_duration_seconds=ceil(duration),
                                              cost=FREE, source=src, cost_source=source("planner", "walk_no_fare", link),
                                              deep_link=link))
            elif mode == "taxi":
                row = next(iter(records(raw, "paths")), {})
                cost = row.get("cost") or {}
                duration = decimal(cost.get("duration")) if isinstance(cost, dict) else None
                if duration is not None:
                    roots = (responses.get(name) for name in (*transit_modes, "taxi_fare"))
                    fare = next((price for root in roots if isinstance(root, dict)
                                 and (price := taxi_estimate(root)) is not None), None)
                    src = source("amap", "web_driving_v5", link, field="route.paths[0].cost.duration")
                    fare_src = source("amap", "web_transit_v5", link, field="route.cost.taxi_fee") if fare else None
                    routes.append(RouteOption(mode=mode, modes=(mode,), origin=origin, destination=destination,
                                              duration_min=ceil(duration / 60), provider_duration_seconds=ceil(duration),
                                              cost=fare, source=src, cost_source=fare_src, deep_link=link))
                else:
                    issues.append("taxi: 行车估算耗时未返回")
        missing = {mode for mode in transit_modes if not any(item.mode == mode and item.cost is not None for item in routes)}
        if missing:
            name = "maps_direction_transit_integrated"
            try:
                raw = await self.clients.call("amap", name, {**params, "city": origin.city, "cityd": destination.city})
                root = raw.get("route", raw) if isinstance(raw, dict) else {}
                src = source("amap", name, link)
                for index, row in enumerate(records(root, "transits", "data", "results")):
                    option = transit_option(row, origin, destination, mode_ids, src, link, index)
                    if option and option.mode in missing:
                        routes.append(option)
            except ProviderError as exc:
                issues.append(str(exc))
        # Prefer priced variants within each class, while preserving the actual mode and source.
        routes.sort(key=lambda item: (item.mode, item.cost is None, item.duration_min))
        status = "partial" if routes and issues else "ok" if routes else "unavailable" if issues else "empty"
        return ToolResult(status=status, data=routes, source=routes[0].source if routes else None,
                          deep_link=link, link_kind="search_fallback", issues=tuple(issues))


def route_seconds(row):
    budget = row.get("cost")
    duration = row.get("duration")
    if duration is None and isinstance(budget, dict):
        duration = budget.get("duration")
    return decimal(duration)


def hotel_record(near, place, row):
    business = row.get("business") or row.get("biz_ext") or {}
    rating = decimal(business.get("rating", row.get("rating"))) if isinstance(business, dict) else None
    distance = decimal(row.get("distance"))
    link, _ = choose_link(row.get("deep_link"), map_search(place.name), {"amap.com"})
    distance_kind = "poi_radius"
    if distance is None:
        distance = distance_m(near.coordinates, place.coordinates)
        distance_kind = "straight_line"
    return HotelCandidate(place=place, rating=rating, distance_m=int(distance), distance_kind=distance_kind, deep_link=link)


def taxi_estimate(root):
    cost = root.get("cost")
    fare = decimal(cost.get("taxi_fee")) if isinstance(cost, dict) else None
    return Money(low=fare, high=fare, basis="estimate", note=TAXI_ESTIMATE_NOTE) if fare is not None else None


def transit_option(row, origin, destination, allowed, src, link, index):
    modes = set()
    names = []
    for segment in records(row, "segments"):
        bus = segment.get("bus") or {}
        if any(segment.get(key) for key in ("railway", "taxi")):
            return None
        for line in records(bus, "buslines"):
            name = text(line.get("name"))
            kind = text(line.get("type"))
            names.append(name)
            modes.add("metro" if "地铁" in (kind + name) else "bus")
    if not modes or not modes.issubset(allowed):
        return None
    duration = route_seconds(row)
    if duration is None:
        return None
    mode = "metro" if "metro" in modes else "bus"
    prefix = f"route.transits[{index}]"
    budget = row.get("cost")
    fare = budget.get("transit_fee") if isinstance(budget, dict) else budget
    fare_field = f"{prefix}.cost.transit_fee" if isinstance(budget, dict) else f"{prefix}.cost"
    if fare is None:
        fare = row.get("transit_fee")
        fare_field = f"{prefix}.transit_fee"
    if fare is None:
        paying_segments = [segment for segment in records(row, "segments") if records(segment.get("bus"), "buslines")]
        segment_fares = [decimal(segment["cost"].get("transit_fee")) if isinstance(segment.get("cost"), dict)
                         else None for segment in paying_segments]
        if segment_fares and all(item is not None for item in segment_fares):
            fare = sum(segment_fares)
            fare_field = f"{prefix}.segments[].cost.transit_fee"
    cost = amount(fare)
    time_field = "duration" if row.get("duration") is not None else "cost.duration"
    return RouteOption(mode=mode, modes=tuple(sorted(modes)), origin=origin, destination=destination,
                       duration_min=ceil(duration / 60), provider_duration_seconds=ceil(duration), cost=cost,
                       source=src.model_copy(update={"field": f"{prefix}.{time_field}"}), deep_link=link,
                       cost_source=src.model_copy(update={"field": fare_field}) if cost else None,
                       line_names=tuple(name for name in names if name))
