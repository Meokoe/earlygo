import asyncio
import csv
import io
from datetime import date, datetime, time, timedelta

import httpx

from reverse_trip.models import FlightQuote, Model, Money, Place, PlaceHint, ScheduledService, ToolResult
from reverse_trip.services.mcp import ProviderError, choose_link
from reverse_trip.services.replay import Replay
from reverse_trip.tools.maps import amount, decimal, distance_m, records, source, text


RAIL_SEATS = {"second_class": "二等座", "hard_seat": "硬座", "first_class": "一等座",
              "soft_seat": "软座", "hard_sleeper": "硬卧", "soft_sleeper": "软卧", "business": "商务座"}
AIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"


class Hub(Model):
    code: str
    place: Place
    kind: str


class HubArgs(Model):
    place: Place
    modes: tuple[str, ...]
    override: Place | None = None


class ServiceArgs(Model):
    origin: Hub
    destination: Hub
    service_date: date


def value(row, *keys):
    fields = {key.replace("_", "").lower(): item for key, item in row.items()}
    for key in keys:
        value = fields.get(key.replace("_", "").lower())
        if value is not None and value != "":
            return value
    return None


def parse_time(value, day, zone):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, zone)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str):
        return None
    try:
        if len(value) <= 8:
            return datetime.combine(day, time.fromisoformat(value), zone)
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=zone) if result.tzinfo is None else result.astimezone(zone)
    except ValueError:
        return None


def rail_arrival(row, dep, zone):
    raw = text(row.get("duration"))
    if raw and ":" in raw:
        try:
            hours, minutes = map(int, raw.split(":"))
            end = dep + timedelta(hours=hours, minutes=minutes)
            reported = text(row.get("arrive_time"))
            return end if not reported or end.strftime("%H:%M") == reported[:5] else None
        except ValueError:
            return None
    end = parse_time(row.get("arrive_time"), dep.date(), zone)
    if end and end <= dep:
        end += timedelta(days=1)
    return end


def rail_seat(row, quote):
    seats = row.get("seats") or {}
    prices = quote.get("prices") or {}
    for seat_code, seat_name in RAIL_SEATS.items():
        available = seats.get(seat_code) or seats.get(seat_name)
        if available and str(available) not in {"无", "--", "候补", "0", "*"}:
            return seat_name, str(available), amount(prices.get(seat_name))
    return None, None, None


def rail_key(row, number_field):
    return tuple(row.get(key) for key in (number_field, "from_station", "to_station", "start_time", "arrive_time"))


def station_name(name):
    return name.removesuffix("火车站").removesuffix("高铁站").removesuffix("站")


class Schedules:
    def __init__(self, settings, clients, maps):
        self.settings = settings
        self.clients = clients
        self.maps = maps
        self.airport_rows = None
        self.airport_index_issue = None
        self.airport_lock = asyncio.Lock()

    async def airport_index(self):
        if self.settings.replay is not None:
            return self.settings.replay.response("catalog:ourairports", {})
        async with self.airport_lock:
            if self.airport_rows is None:
                try:
                    async with httpx.AsyncClient(follow_redirects=True, timeout=8) as client:
                        response = await client.get(AIRPORTS_URL)
                        response.raise_for_status()
                except httpx.HTTPError:
                    try:
                        snapshot = Replay(self.settings.storage)
                        self.airport_rows = snapshot.response("catalog:ourairports", {})
                    except (ValueError, ProviderError):
                        raise ProviderError("flight", "airport_index_unavailable") from None
                    day = snapshot.recorded_at.astimezone(self.settings.zone).date()
                    self.airport_index_issue = f"flight: 机场目录下载失败，使用 {day} 的机场位置记录"
                else:
                    self.airport_rows = [row for row in csv.DictReader(io.StringIO(response.text))
                                         if row["iso_country"] == "CN" and row["iata_code"]
                                         and row["scheduled_service"] == "yes"]
            return self.airport_rows

    async def hubs(self, place, modes, override=None):
        link = self.settings.config["sources"]["amap"]["fallback"]
        hubs, issues = [], []
        for mode in modes:
            kind = self.settings.modes[mode]["hub"]
            try:
                if kind == "rail_station":
                    candidates = await self.rail_hubs(place, override, issues)
                elif kind == "airport":
                    candidates = await self.airport_hubs(place, override, issues)
                else:
                    issues.append(f"{mode}: 缺少枢纽索引适配器")
                    continue
                if not candidates:
                    issues.append(f"{mode}: 搜索范围内未核实到可用枢纽")
                hubs.extend(candidates)
            except (ProviderError, httpx.HTTPError) as exc:
                issues.append(str(exc) if isinstance(exc, ProviderError) else "airport_index_unavailable")
        status = "partial" if hubs and issues else "ok" if hubs else "unavailable" if issues else "empty"
        return ToolResult(status=status, data=hubs, deep_link=link, link_kind="search_fallback", issues=tuple(issues))

    async def station_codes(self, queries, issues):
        codes = {}
        for query in queries:
            try:
                raw = await self.clients.call("rail", "search-stations", {"query": query, "limit": 8})
            except ProviderError as exc:
                issues.append(str(exc))
                continue
            for row in records(raw, "stations"):
                name, code = station_name(text(row.get("name"))), text(row.get("code"))
                if name and code:
                    codes.setdefault(name, code)
        return codes

    async def rail_hubs(self, place, override, issues):
        if override:
            name = station_name(override.name)
            codes = await self.station_codes((name,), issues)
            return [Hub(code=codes[name], place=override, kind="rail_station")] if name in codes else []

        config = self.settings.config["sources"]["rail"]
        limit = config["hub_candidate_limit"]
        radius = config["hub_search_radius_m"]
        city = place.city.removesuffix("市")
        queries = dict.fromkeys(name.rstrip("市区县") for name in (place.district, place.city) if name)
        codes = await self.station_codes(queries, issues)
        try:
            nearby = await self.maps.nearby_rail_stations(place, radius)
        except ProviderError as exc:
            issues.append(str(exc))
            nearby = []

        candidates = {}
        checked_names = set(codes)
        extra_checks = 0
        nearest = sorted(nearby, key=lambda station: distance_m(place.coordinates, station.coordinates))
        for station in nearest:
            name = station_name(station.name)
            if name and name not in checked_names and len(candidates) < limit and extra_checks < limit:
                checked_names.add(name)
                extra_checks += 1
                verified = await self.station_codes((name,), issues)
                if name in verified:
                    codes[name] = verified[name]
            if name in codes:
                candidates.setdefault(codes[name], station)

        remaining = [(name, code) for name, code in codes.items() if code not in candidates]
        truncated = len(candidates) + len(remaining) > limit or len(nearest) > limit
        for name, code in remaining[:max(0, limit - len(candidates))]:
            found = await self.maps.resolve(PlaceHint(text=f"{name}站", city=place.city, exact=True))
            station = next((entry for entry in found.data or ()
                            if (entry.city_code == place.city_code or entry.city == place.city)
                            and (station_name(entry.name) == name or
                                 entry.source.tool in {"maps_geo", "web_geocode_v3"}
                                 and entry.name.endswith(f"{name}站"))), None)
            if station:
                candidates[code] = station
            else:
                issues.extend(found.issues or (f"{name}站: 枢纽坐标未核实",))

        ranked = sorted(candidates, key=lambda code: distance_m(place.coordinates, candidates[code].coordinates))
        city_station = codes.get(city)
        if limit > 1 and city_station in ranked[1:]:
            # Preserve the named city hub alongside the nearest candidates.
            ranked.remove(city_station)
            ranked.insert(1, city_station)
        if truncated:
            issues.append(f"rail: 自动搜索每端最多核查 {limit} 个候选车站")
        return [Hub(code=code, place=candidates[code], kind="rail_station") for code in ranked[:limit]]

    async def airport_hubs(self, place, override, issues):
        if override and override.name.endswith("站"):
            return []
        config = self.settings.config["sources"]["flight"]
        tolerance_m = 8000
        center = (override or place).coordinates
        radius = tolerance_m if override else config["hub_search_radius_m"]
        limit = 1 if override else config["hub_candidate_limit"]
        ranked = []
        for row in await self.airport_index():
            coordinates = f"{row['longitude_deg']},{row['latitude_deg']}"
            distance = distance_m(center, coordinates)
            if distance <= radius:
                ranked.append((distance, row["iata_code"], row["name"], coordinates))
        if self.airport_index_issue:
            issues.append(self.airport_index_issue)
        hubs = []
        for _, code, name, coordinates in sorted(ranked)[:limit]:
            if override:
                hubs.append(Hub(code=code, place=override, kind="airport"))
                continue
            found = await self.maps.resolve(PlaceHint(text=name, exact=True))
            airport = next((entry for entry in found.data or ()
                            if distance_m(entry.coordinates, coordinates) <= tolerance_m), None)
            if airport:
                hubs.append(Hub(code=code, place=airport, kind="airport"))
            else:
                issues.extend(found.issues or (f"{name}: 枢纽坐标未核实",))
        if len(ranked) > limit and not override:
            issues.append(f"flight: 自动搜索每端最多核查 {limit} 个候选机场")
        return hubs

    async def rail(self, origin, destination, service_date):
        fallback = self.settings.config["sources"]["rail"]["fallback"]
        params = {"from_station": origin.code, "to_station": destination.code, "train_date": str(service_date)}
        try:
            raw = await self.clients.call("rail", "query-tickets", params)
        except ProviderError as exc:
            return self.unavailable(fallback, exc)
        if isinstance(raw, dict) and raw.get("train_date") not in (None, str(service_date)):
            return self.unavailable(fallback, ProviderError("rail", "service_date_mismatch"))
        rows = records(raw, "trains", "data")
        matching = [row for row in rows if row.get("from_station_code") == origin.code
                    and row.get("to_station_code") == destination.code]
        replay = self.settings.replay is not None
        quote_issues = ()
        quotes = {}
        # Legacy recordings and missing live seat-level fares use the separate price lookup.
        needs_quote = bool(rows) if replay else any(
            available and fare is None for _, available, fare in (rail_seat(row, row) for row in matching))
        if needs_quote:
            try:
                payload = await self.clients.call("rail", "query-ticket-price", params)
                if isinstance(payload, dict) and payload.get("train_date") not in (None, str(service_date)):
                    quote_issues = ("rail: price_date_mismatch",)
                else:
                    quotes = {rail_key(row, "train_code"): row for row in records(payload, "data", "trains")}
            except ProviderError as exc:
                quote_issues = (str(exc),)
        src = source("12306", "query-tickets", fallback, day=service_date)
        fare_src = source("12306", "query-ticket-price", fallback, day=service_date)
        inline_fare_src = src.model_copy(update={"field": "trains[].prices"})
        services = {}
        zone = self.settings.zone
        for row in matching:
            number = text(row.get("train_no"))
            departure = parse_time(row.get("start_time"), service_date, zone)
            arrival = rail_arrival(row, departure, zone) if departure else None
            if not (number and departure and arrival and arrival > departure):
                continue
            fare_class, available, fare = rail_seat(row, {} if replay else row)
            price_source = inline_fare_src
            if available and fare is None:
                _, _, fare = rail_seat(row, quotes.get(rail_key(row, "train_no"), {}))
                price_source = fare_src
            if not available:
                continue
            identifier = f"{service_date}:{number}:{origin.code}:{destination.code}"
            link, kind = choose_link(row.get("deep_link"), fallback, {"12306.cn"})
            services[identifier] = ScheduledService(id=identifier, mode="rail", number=number, service_date=service_date,
                            origin=origin.place, destination=destination.place, scheduled_departure=departure,
                            scheduled_arrival=arrival, fare=fare, fare_class=fare_class, availability=available,
                            source=src.model_copy(update={"record_id": identifier}), deep_link=link, link_kind=kind,
                            fare_source=price_source.model_copy(update={"record_id": identifier}) if fare else None)
        return ToolResult(status="partial" if quote_issues else "ok" if services else "empty",
                          data=list(services.values()), source=src, deep_link=fallback, link_kind="search_fallback", issues=quote_issues)

    async def flights(self, origin, destination, service_date):
        fallback = self.settings.config["sources"]["flight"]["fallback"]
        try:
            raw = await self.clients.call("flight", "searchFlightsByDepArr",
                                          {"dep": origin.code, "arr": destination.code, "date": str(service_date)})
        except ProviderError as exc:
            return self.unavailable(fallback, exc)
        rows = records(raw, "data", "flights", "list", "results")
        src = source("VariFlight", "searchFlightsByDepArr", fallback, day=service_date)
        fare_src = source("VariFlight", "getFlightPriceByCities", fallback, day=service_date)
        quote_issues = ()
        quotes = []
        if rows:
            try:
                raw_prices = await self.clients.call("flight", "getFlightPriceByCities",
                                                     {"dep_city": origin.code, "arr_city": destination.code,
                                                      "dep_date": str(service_date)})
                quotes = records(raw_prices, "data", "flights", "list", "results")
            except ProviderError as exc:
                quote_issues = (str(exc),)
        services = []
        for row in rows:
            service = flight_service(row, quotes, origin, destination, service_date, self.settings.zone,
                                     src, fare_src, fallback)
            if service:
                services.append(service)
        if rows and not services:
            quote_issues += ("flight: schedule_payload_unmatched",)
        status = "partial" if quote_issues else "ok" if services else "empty"
        return ToolResult(status=status, data=services, source=src, deep_link=fallback,
                          link_kind="search_fallback", issues=quote_issues)

    @staticmethod
    def unavailable(link, exc):
        return ToolResult(status="unavailable", issues=(str(exc),), deep_link=link, link_kind="search_fallback")


def flight_service(row, prices, origin, destination, day, zone, src, fare_src, fallback):
    number = text(value(row, "FlightNo", "flightNumber", "fnum"))
    dep_code = text(value(row, "FlightDepcode", "depAirportCode", "depCode", "dep"))
    arr_code = text(value(row, "FlightArrcode", "arrAirportCode", "arrCode", "arr"))
    if not number or (dep_code, arr_code) != (origin.code, destination.code):
        return None
    departure = parse_time(value(row, "FlightDeptimePlanDate", "FlightDeptimePlan", "scheduledDeparture", "depTime"), day, zone)
    raw_arrival = value(row, "FlightArrtimePlanDate", "FlightArrtimePlan", "scheduledArrival", "arrTime")
    arrival = parse_time(raw_arrival, day, zone)
    if not departure or departure.date() != day or not arrival:
        return None
    if arrival <= departure and isinstance(raw_arrival, str) and len(raw_arrival) <= 8:
        arrival += timedelta(days=1)
    if arrival <= departure:
        return None
    matching = [price for price in prices if text(value(price, "flightNo", "flightNumber", "fnum")) == number
                and text(value(price, "depAirportCode", "depCode", "FlightDepcode", "dep")) == origin.code
                and text(value(price, "arrAirportCode", "arrCode", "FlightArrcode", "arr")) == destination.code
                and quote_matches_departure(price, departure, zone)]
    quote = min((item for price in matching for item in flight_fares(price)), key=lambda item: item.total, default=None)
    fare = Money(low=quote.total, high=quote.total) if quote else None
    identifier = f"{day}:{number}:{origin.code}:{destination.code}"
    native = value(row, "deepLink", "bookingUrl") or next((value(price, "deepLink", "bookingUrl")
                                                          for price in matching if value(price, "deepLink", "bookingUrl")), None)
    link, kind = choose_link(native, fallback, {"variflight.com"})
    return ScheduledService(id=identifier, mode="flight", origin=origin.place, destination=destination.place,
                            number=number, service_date=day, scheduled_departure=departure, scheduled_arrival=arrival,
                            estimated_departure=parse_time(value(row, "FlightDeptimeReadyDate", "FlightDeptimeReady", "estimatedDeparture"), day, zone),
                            estimated_arrival=parse_time(value(row, "FlightArrtimeReadyDate", "FlightArrtimeReady", "estimatedArrival"), arrival.date(), zone),
                            provider_forecast_departure=parse_time(value(row, "VeryZhunReadyDeptimeDate"), day, zone),
                            provider_forecast_arrival=parse_time(value(row, "VeryZhunReadyArrtimeDate"), arrival.date(), zone),
                            checkin_cutoff=parse_time(value(row, "LastCheckinTime"), day, zone),
                            status=text(value(row, "FlightState", "flightStatus", "status")) or None,
                            fare=fare, fare_class=f"{quote.cabin_name} 含税费" if quote else None,
                            availability="查询时有报价" if quote else None, fare_complete=quote is not None, flight_quote=quote,
                            source=src.model_copy(update={"record_id": identifier}), deep_link=link, link_kind=kind,
                            fare_source=fare_src.model_copy(update={"record_id": identifier,
                                "field": "data[].cabins[].price + data[].tax + data[].oilfee"}) if quote else None)


def quote_matches_departure(row, departure, zone):
    reported = value(row, "FlightDeptimePlanDate", "scheduledDeparture")
    if reported is not None:
        if isinstance(reported, str) and len(reported) <= 8:
            return False
        return parse_time(reported, departure.date(), zone) == departure
    declared_date = value(row, "depDate", "flightDate")
    if isinstance(declared_date, str) and declared_date == departure.date().isoformat():
        return True
    if isinstance(declared_date, str) and len(declared_date) <= 8:
        return False
    parsed = parse_time(declared_date, departure.date(), zone)
    return parsed is not None and parsed.date() == departure.date()


def flight_fares(row):
    tax = decimal(value(row, "tax"))
    fuel = decimal(value(row, "oilfee", "fuelFee"))
    if tax is None or fuel is None:
        return
    for item in [row, *records(row, "cabinPrices", "cabins", "prices")]:
        fare = decimal(value(item, "price", "salePrice", "ticketPrice"))
        cabin_class = text(value(item, "cabinClass", "cabin", "seatClass"))
        if fare is None or not cabin_class:
            continue
        yield FlightQuote(cabin_class=cabin_class, cabin_name=text(value(item, "className")) or cabin_class,
                          cabin_code=text(value(item, "cabinCode")) or None, base_fare=fare, tax=tax, fuel_fee=fuel)
