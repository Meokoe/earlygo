import asyncio
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from anyio import ClosedResourceError

from reverse_trip.agents import Planner
from reverse_trip.chains import PlaceChoicesNeeded, normalize
from reverse_trip.engine import ReverseEngine, evidence_requests
from reverse_trip.models import (HotelCandidate, HotelVisit, Money, Place, PlaceHint, PlanRequest, PlanRequestDraft,
                                 RouteOption, ScheduledService, Source, ToolResult, Transport)
from reverse_trip.rag import Document, Rag, SEED_PATH
from reverse_trip.services.config import Settings
from reverse_trip.services.mcp import ProviderError, RailConnection, ReadClients, _stream_pair, unpack
from reverse_trip.tools import EngineArgs, registry
from reverse_trip.tools.maps import Maps, taxi_estimate
from reverse_trip.tools.schedules import Hub, Schedules, flight_service
from web.plan_display import can_merge, departure_order, rail_arrival_comparison


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.now = datetime.now(self.settings.zone)
        self.src = Source(provider="unit", tool="constraint", retrieved_at=self.now)
        self.place = Place(id="a", name="A", city="A", city_code="A", coordinates="0,0",
                           timezone=self.settings.zone.key, precision="area_estimate", source=self.src)
        self.other = self.place.model_copy(update={"id": "b", "name": "B"})
        self.request = PlanRequest(origin=self.place, destination=self.other,
                                   arrive_by=self.now + timedelta(hours=30), transport=Transport())

    def test_rail_connection_is_shared_and_reopens_on_disconnect(self):
        events = []
        reply = SimpleNamespace(structured_content={"trains": []}, is_error=False)
        first = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
        second = SimpleNamespace(call_tool=AsyncMock(return_value=reply))
        sessions = iter((first, second))

        @asynccontextmanager
        async def open_session(timeout, *, use_proxy=False):
            events.append("open")
            try:
                yield next(sessions)
            finally:
                events.append("close")

        async def run():
            connection = RailConnection(2)
            clients = [ReadClients(self.settings, rail_connection=connection) for _ in range(2)]
            try:
                await connection.warmup()
                await asyncio.gather(*(client.call("rail", "query-tickets", {}) for client in clients))
                self.assertEqual(events, ["open"])
                self.assertEqual(first.call_tool.await_count, 2)
                first.call_tool.side_effect = ClosedResourceError
                self.assertEqual(await clients[0].call("rail", "query-tickets", {}), {"trains": []})
                second.call_tool.assert_awaited_once()
                self.assertEqual(events, ["open", "close", "open"])
            finally:
                await connection.close()

        with patch("reverse_trip.services.mcp._rail_session", open_session):
            asyncio.run(run())
        self.assertEqual(events, ["open", "close", "open", "close"])

    def test_station_catalog_is_loaded_once_and_used_without_stdio(self):
        station = SimpleNamespace(name="福州", code="FZS")
        index = SimpleNamespace(stations=[station], load_stations=AsyncMock(),
                                search_stations=AsyncMock(return_value=SimpleNamespace(stations=[station])))

        async def run():
            connection = RailConnection(2)
            clients = [ReadClients(self.settings, rail_connection=connection) for _ in range(2)]
            replies = await asyncio.gather(*(client.call("rail", "search-stations", {"query": "福州"})
                                             for client in clients))
            self.assertEqual([row["stations"][0]["code"] for row in replies], ["FZS", "FZS"])

        with patch("reverse_trip.services.mcp.StationService", return_value=index), \
             patch("reverse_trip.services.mcp._rail_session") as open_session:
            asyncio.run(run())
        index.load_stations.assert_awaited_once()
        open_session.assert_not_called()

    def test_rail_uses_inline_real_fare_without_duplicate_price_query(self):
        first = Hub(code="FZS", place=self.place, kind="rail_station")
        last = Hub(code="WBS", place=self.other, kind="rail_station")
        day = self.request.arrive_by.date()
        tickets = {"train_date": str(day), "trains": [{
            "train_no": "G1234", "from_station": "福州", "to_station": "武夷山北",
            "from_station_code": "FZS", "to_station_code": "WBS",
            "start_time": "08:00", "arrive_time": "09:11", "duration": "01:11",
            "seats": {"second_class": "有"}, "prices": {"二等座": "137.5"},
        }]}
        clients = SimpleNamespace(call=AsyncMock(return_value=tickets))
        result = asyncio.run(Schedules(self.settings, clients, None).rail(first, last, day))
        clients.call.assert_awaited_once_with("rail", "query-tickets", {
            "from_station": "FZS", "to_station": "WBS", "train_date": str(day),
        })
        self.assertEqual(str(result.data[0].fare.low), "137.5")
        self.assertEqual(result.data[0].fare_source.tool, "query-tickets")

    def test_unknown_fare_is_preserved_and_buffer_profiles_share_engine(self):
        route = RouteOption(mode="taxi", origin=self.place, destination=self.other, source=self.src,
                            duration_min=20, deep_link="https://www.amap.com/search")
        variants = []
        for profile in ("conservative", "compact"):
            engine = ReverseEngine(self.request, profile, self.settings.config, self.now)
            nodes = engine.route(engine.anchor(), route)
            variants.append(engine.finalize("taxi", nodes))
            self.assertEqual(nodes[-1].uncertainty.precision, "area_estimate")
            self.assertIn("wait_time_unknown", nodes[-1].uncertainty.flags)
            self.assertIn("duration_time_basis_unverified", nodes[-1].uncertainty.flags)
            self.assertEqual(nodes[-1].planned_minutes, 30 if profile == "conservative" else 22)
            self.assertEqual(nodes[-1].pickup_wait_buffer_minutes, 5 if profile == "conservative" else 0)
            self.assertEqual(nodes[-1].accumulated_cost.unverified_node_ids, (nodes[-1].id,))
            self.assertIsNone(nodes[-1].cost_range)
        self.assertLess(variants[0].latest_departure, variants[1].latest_departure)

    def test_timeline_costs_accumulate_from_departure(self):
        engine = ReverseEngine(self.request, "compact", self.settings.config, self.now)
        nodes = engine.anchor()
        for label, fare in (("末段", Money(low=12, high=12)), ("中段", None), ("首段", Money(low=5, high=9))):
            nodes = engine.node(nodes, "local", label, self.place, self.other, nodes[-1].latest_arrival, 10, cost=fare)

        steps = list(departure_order(nodes))
        self.assertEqual([node.label for node, _ in steps], ["首段", "中段", "末段", "到达锚点"])
        self.assertEqual([(cost.known_low, cost.known_high) for _, cost in steps], [(5, 9), (5, 9), (17, 21), (17, 21)])
        self.assertEqual([cost.unverified_node_ids for _, cost in steps], [(), (nodes[2].id,), (nodes[2].id,), (nodes[2].id,)])

    def test_merge_requires_same_map_candidate_and_fare(self):
        route = RouteOption(mode="taxi", origin=self.place, destination=self.other, source=self.src,
                            duration_min=20, route_id="same-lookup:0", deep_link="https://www.amap.com/search",
                            cost=taxi_estimate({"cost": {"taxi_fee": "13"}}))
        steady = ReverseEngine(self.request, "conservative", self.settings.config, self.now)
        compact = ReverseEngine(self.request, "compact", self.settings.config, self.now)
        reference = steady.finalize("taxi", steady.route(steady.anchor(), route))

        def compact_plan(option):
            return compact.finalize("taxi", compact.route(compact.anchor(), option))

        self.assertTrue(can_merge(reference, compact_plan(route)))
        for change in ({"route_id": None}, {"route_id": "same-lookup:1"}, {"cost": None}):
            self.assertFalse(can_merge(reference, compact_plan(route.model_copy(update=change))))

    def test_rail_arrival_comparison_keeps_the_date_across_midnight(self):
        def variant(number, scheduled_arrival):
            service = SimpleNamespace(id=number, number=number, mode="rail", destination=self.other,
                                      scheduled_arrival=scheduled_arrival)
            return SimpleNamespace(nodes=(SimpleNamespace(service=service),))

        first = variant("G1640", datetime(2026, 12, 11, 20, 13, tzinfo=self.settings.zone))
        second = variant("G1648", datetime(2026, 12, 12, 9, 11, tzinfo=self.settings.zone))
        view = rail_arrival_comparison(first, second)
        self.assertIn("12-11 20:13", view)
        self.assertIn("12-12 09:11", view)
        self.assertIn("相差 12 小时 58 分钟", view)
        self.assertIsNone(rail_arrival_comparison(first, first))

    def test_location_city_is_optional_and_override_filters_candidates(self):
        draft = PlanRequestDraft(origin=PlaceHint(text="A"), destination=PlaceHint(text="B"),
                                 arrival_date=self.request.arrive_by.date(), arrival_clock="18:00")
        target = self.other.model_copy(update={"city": "乙市"})
        outside = self.place.model_copy(update={"city": "甲市"})

        async def resolve(args):
            data = [target] if args.place.text == "B" else [self.place]
            if args.place.city:
                data = [outside, self.place]
            return ToolResult(status="ok", data=data)

        detected = asyncio.run(normalize(draft, self.settings, resolve, self.now))
        self.assertEqual((detected.origin.city, detected.destination.city), ("A", "乙市"))
        self.assertIsNone(detected.departure_hub)
        self.assertIsNone(detected.arrival_hub)
        self.assertEqual(detected.transport.allowed_modes, ())
        manual = draft.model_copy(update={"origin": PlaceHint(text="A", city="甲")})
        selected = asyncio.run(normalize(manual, self.settings, resolve, self.now))
        self.assertEqual(selected.origin.city, "甲市")

    def test_location_choices_cover_same_name_and_similar_name_matches(self):
        draft = PlanRequestDraft(origin=PlaceHint(text="甲公园"), destination=PlaceHint(text="乙医院"),
                                 arrival_date=self.request.arrive_by.date(), arrival_clock="18:00")
        parks = [self.place.model_copy(update={"id": f"park-{i}", "name": "甲公园",
                                              "coordinates": f"{i},0", "address": f"{i}号"})
                 for i in (1, 2)]
        hospitals = [self.other.model_copy(update={"id": f"hospital-{side}", "name": f"乙医院{side}门诊部"})
                     for side in ("东", "西")]

        async def resolve(args):
            return ToolResult(status="ok", data=parks if args.place.text == "甲公园" else hospitals)

        with self.assertRaises(PlaceChoicesNeeded) as error:
            asyncio.run(normalize(draft, self.settings, resolve, self.now))
        origin, destination = error.exception.choices
        self.assertEqual((origin.field, destination.field), ("origin", "destination"))
        self.assertEqual(origin.candidates, tuple(parks))
        self.assertEqual(destination.candidates, tuple(hospitals))
        chosen = draft.model_copy(update={"origin": PlaceHint(text="甲公园", match_id=parks[1].id),
                                          "destination": PlaceHint(text="乙医院", match_id=hospitals[0].id)})
        result = asyncio.run(normalize(chosen, self.settings, resolve, self.now))
        self.assertEqual((result.origin, result.destination), (parks[1], hospitals[0]))

    def test_rail_station_search_falls_back_from_district_to_city(self):
        def response(data):
            return SimpleNamespace(structured_content=data, is_error=False)

        call_tool = AsyncMock(side_effect=[
            response({"success": False, "error": "未找到匹配的车站", "stations": []}),
            response({"success": True, "stations": [
                {"name": "甲城南", "code": "ABC"},
                {"name": "甲城北", "code": "XYZ"},
            ]}),
            response({"success": False, "error": "铁路接口不可用"}),
        ])

        @asynccontextmanager
        async def session(_provider):
            try:
                yield SimpleNamespace(call_tool=call_tool)
            except Exception as exc:
                raise ExceptionGroup("MCP task group", [exc]) from None

        clients = ReadClients(self.settings)
        clients.session = session
        self.settings.config["sources"]["rail"]["hub_candidate_limit"] = 1
        place = self.place.model_copy(update={"city": "甲城市", "district": "乙县"})
        station = place.model_copy(update={"name": "甲城南站"})
        maps = SimpleNamespace(resolve=AsyncMock(return_value=ToolResult(status="ok", data=[station])),
                               nearby_rail_stations=AsyncMock(return_value=[]))
        schedules = Schedules(self.settings, clients, maps)
        result = asyncio.run(schedules.hubs(place, ("rail",)))

        self.assertEqual(result.status, "partial")
        self.assertEqual([hub.code for hub in result.data], ["ABC"])
        maps.resolve.assert_awaited_once()
        self.assertEqual([call.args[1]["query"] for call in call_tool.await_args_list], ["乙", "甲城"])
        with self.assertRaisesRegex(ProviderError, "rail: upstream_query_failed"):
            asyncio.run(clients.call("rail", "query-tickets", {}))

    def test_nearby_rail_stations_cross_city_lines_and_require_exact_station_codes(self):
        place = self.place.model_copy(update={"city": "甲城市", "district": "乙县"})
        near = self.other.model_copy(update={"name": "丙城南站", "city": "丙城市", "coordinates": "0.09,0"})
        far = self.other.model_copy(update={"name": "丁城站", "city": "丁城市", "coordinates": "0.15,0"})
        unverified = self.other.model_copy(update={"name": "待建站", "coordinates": "0.01,0"})
        maps = SimpleNamespace(nearby_rail_stations=AsyncMock(return_value=[far, unverified, near]),
                               resolve=AsyncMock())

        async def call(_provider, _tool, params):
            stations = {
                "待建": [{"name": "待建东", "code": "XZY"}],
                "丙城南": [{"name": "丙城南", "code": "ABC"}],
                "丁城": [{"name": "丁城", "code": "XYZ"}],
            }
            return {"stations": stations.get(params["query"], [])}

        clients = SimpleNamespace(call=AsyncMock(side_effect=call))
        schedules = Schedules(self.settings, clients, maps)
        result = asyncio.run(schedules.hubs(place, ("rail",)))
        self.assertEqual([(hub.code, hub.place.city) for hub in result.data], [("ABC", "丙城市"), ("XYZ", "丁城市")])
        maps.resolve.assert_not_awaited()

        maps.nearby_rail_stations.reset_mock()
        manual = asyncio.run(schedules.hubs(place, ("rail",), override=far))
        self.assertEqual([hub.code for hub in manual.data], ["XYZ"])
        maps.nearby_rail_stations.assert_not_awaited()

    def test_nearby_airports_can_be_in_another_city(self):
        airport = self.other.model_copy(update={"name": "乙城机场", "city": "乙城市", "coordinates": "0.15,0"})
        wrong = airport.model_copy(update={"city": "丁城市", "coordinates": "3,0"})
        maps = SimpleNamespace(resolve=AsyncMock(return_value=ToolResult(status="ok", data=[wrong, airport])))
        schedules = Schedules(self.settings, None, maps)
        schedules.airport_index = AsyncMock(return_value=[
            {"iata_code": "FAR", "name": "远处机场", "longitude_deg": "4", "latitude_deg": "0"},
            {"iata_code": "BYC", "name": "乙城机场", "longitude_deg": "0.15", "latitude_deg": "0"},
        ])
        result = asyncio.run(schedules.hubs(self.place, ("flight",)))
        self.assertEqual([(hub.code, hub.place.city) for hub in result.data], [("BYC", "乙城市")])
        maps.resolve.assert_awaited_once()

    def test_amap_sdk_and_taxi_field_contract(self):
        reader, writer = object(), object()
        self.assertEqual(_stream_pair(iter((reader, writer))), (reader, writer))
        self.assertEqual(_stream_pair((reader, writer, None)), (reader, writer))
        with self.assertRaises(ValueError):
            _stream_pair((reader,))
        fare = taxi_estimate({"cost": {"taxi_fee": "13"}})
        self.assertEqual(fare.low, fare.high)
        self.assertEqual(str(fare.low), "13")
        self.assertIn("不含网约车动态调价和叫车等待", fare.note)
        self.assertIsNone(taxi_estimate({"taxi_cost": "13"}))

    def test_variflight_wire_format_and_exact_fare_match(self):
        departure = self.now.replace(hour=15, minute=0, second=0, microsecond=0)
        arrival = departure + timedelta(hours=2, minutes=15)
        origin = Hub(code="AAA", place=self.place, kind="airport")
        destination = Hub(code="BBB", place=self.other, kind="airport")
        row = {"FlightNo": "ZZ123", "FlightDepcode": "AAA", "FlightArrcode": "BBB", "FlightState": "计划",
               "FlightDeptimePlanDate": departure.strftime("%Y-%m-%d %H:%M:%S"),
               "FlightArrtimePlanDate": arrival.strftime("%Y-%m-%d %H:%M:%S"),
               "FlightArrtimeReadyDate": "", "VeryZhunReadyArrtimeDate": (arrival - timedelta(minutes=10)).isoformat(),
               "LastCheckinTime": (departure - timedelta(minutes=30)).isoformat()}
        wrapped = SimpleNamespace(structured_content=None, is_error=False, content=[SimpleNamespace(type="text", text=
                                  "Flight search results: " + repr({"code": 200, "data": [row]}))])
        payload = unpack(wrapped, "flight")
        quote = {"flightno": "ZZ123", "flightdepcode": "AAA", "flightarrcode": "BBB",
                 "flightdeptimeplandate": int(departure.timestamp()), "tax": "50", "oilfee": "80",
                 "cabins": [{"cabinclass": "Y", "classname": "经济舱", "cabincode": "M", "price": 1480}]}

        def build(prices):
            return flight_service(payload["data"][0], prices, origin, destination, departure.date(), self.settings.zone,
                                  self.src, self.src, "https://app.variflight.com/trip/")

        service = build([quote])
        self.assertEqual(service.status, "计划")
        self.assertEqual(service.scheduled_departure, departure)
        self.assertIsNone(service.estimated_arrival)
        self.assertEqual(service.provider_forecast_arrival, arrival - timedelta(minutes=10))
        self.assertEqual(service.checkin_cutoff, departure - timedelta(minutes=30))
        self.assertEqual(service.fare.low, 1610)
        self.assertEqual(service.flight_quote.cabin_code, "M")
        for incomplete_quote in ({**quote, "tax": None}, {**quote, "oilfee": None},
                                 {**quote, "flightdeptimeplandate": int(departure.timestamp()) - 86400},
                                 {**quote, "flightdeptimeplandate": None, "depdate": "15:00"},
                                 {**quote, "flightno": ""}):
            with self.subTest(incomplete_quote=incomplete_quote):
                unmatched = build([incomplete_quote])
                self.assertIsNone(unmatched.fare)
                self.assertIsNone(unmatched.flight_quote)
                self.assertEqual(unmatched.status, "计划")

    def test_amap_geocode_results_are_used_when_search_omits_coordinates(self):
        self.settings.replay = object()
        clients = ReadClients(self.settings)
        clients.call = AsyncMock(side_effect=[{"pois": [{"name": "A"}]}, {"results": [{
            "location": "119,26", "city": "甲市", "citycode": "A", "adcode": "100001"}]}])
        result = asyncio.run(Maps(clients, self.settings).resolve(PlaceHint(text="A", city="甲市")))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.data[0].coordinates, "119,26")
        self.assertEqual(result.data[0].source.tool, "maps_geo")

    def test_live_place_lookup_falls_back_when_web_connection_fails(self):
        clients = ReadClients(self.settings)
        clients.call = AsyncMock(return_value={"pois": [{"name": "A", "location": "119,26",
                                                          "cityname": "甲市", "citycode": "A"}]})
        maps = Maps(clients, self.settings)
        maps.web_data = AsyncMock(side_effect=ProviderError("amap", "ConnectError"))
        result = asyncio.run(maps.resolve(PlaceHint(text="A")))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.data[0].source.tool, "maps_text_search")
        clients.call.assert_awaited_once_with("amap", "maps_text_search", {"keywords": "A"})

    def test_live_village_resolution_uses_the_qualified_address(self):
        clients = ReadClients(self.settings)
        clients.call = AsyncMock()
        maps = Maps(clients, self.settings)
        maps.web_data = AsyncMock(return_value={"geocodes": [
            {"formatted_address": "某省甲市乙镇丙村", "location": "119,26", "city": "甲市", "citycode": "A"},
        ]})
        result = asyncio.run(maps.resolve(PlaceHint(text="甲市乙镇丙村")))
        maps.web_data.assert_awaited_once_with("geocode/geo", {"address": "甲市乙镇丙村"}, version="v3")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.data[0].source.tool, "web_geocode_v3")
        self.assertEqual(result.data[0].precision, "area_estimate")
        clients.call.assert_not_awaited()

    def test_amap_full_hotel_poi_supplies_coordinates_and_rating(self):
        clients = ReadClients(self.settings)
        clients.call = AsyncMock(return_value={"pois": [{"name": "酒店 A"}]})
        maps = Maps(clients, self.settings)
        maps.web_data = AsyncMock(return_value={"pois": [{"name": "酒店 A", "id": "hotel-a", "location": "119,26",
                                                 "cityname": "甲市", "citycode": "A", "distance": "500",
                                                 "business": {"rating": "4.7"}}]})
        result = asyncio.run(maps.hotels(self.other))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.data[0].place.source.tool, "web_poi_around_v5")
        self.assertEqual(str(result.data[0].rating), "4.7")
        self.assertEqual(result.data[0].distance_m, 500)
        self.assertIsNone(result.data[0].room_price)

    def test_live_walking_uses_amap_web_route_with_duration_provenance(self):
        clients = ReadClients(self.settings)
        clients.call = AsyncMock()
        maps = Maps(clients, self.settings)
        maps.web_route = AsyncMock(return_value={"paths": [{"cost": {"duration": "90"}}]})
        result = asyncio.run(maps.routes(self.place, self.other, ("walk",), self.now))
        maps.web_route.assert_awaited_once_with("walking", self.place, self.other, {})
        clients.call.assert_not_awaited()
        self.assertEqual(result.data[0].provider_duration_seconds, 90)
        self.assertEqual(result.data[0].source.field, "route.paths[0].cost.duration")

    def test_both_scheduled_modes_share_cross_date_constraints(self):
        anchor = self.request.arrive_by.replace(hour=7, minute=0, second=0, microsecond=0)
        request = self.request.model_copy(update={"arrive_by": anchor})
        departure = anchor.replace(hour=22) - timedelta(days=1)
        arrival = anchor.replace(hour=1)
        for mode in ("rail", "flight"):
            engine = ReverseEngine(request, "compact", self.settings.config, departure - timedelta(hours=4))
            service = ScheduledService(id=mode, mode=mode, number=mode, service_date=departure.date(),
                                       origin=self.place, destination=self.other, scheduled_departure=departure,
                                       scheduled_arrival=arrival, source=self.src, deep_link="https://www.amap.com/search")
            nodes = engine.scheduled(engine.anchor(), service)
            self.assertEqual([node.layer for node in nodes], ["anchor", "wait", "scheduled", "terminal"])
            self.assertEqual(nodes[-2].planned_minutes, 180)
            self.assertIsNone(nodes[1].cost_range)
            self.assertIn(nodes[1].id, nodes[-1].accumulated_cost.unverified_node_ids)
            self.assertLess(nodes[-1].latest_arrival, departure)
            too_late = service.model_copy(update={"estimated_arrival": anchor + timedelta(minutes=1)})
            self.assertIsNone(engine.scheduled(engine.anchor(), too_late))

    def test_soft_nodes_only_request_evidence(self):
        request = self.request.model_copy(update={"hotel": HotelVisit(purpose="drop_bags")})
        engine = ReverseEngine(request, "compact", self.settings.config, self.now)
        anchor = engine.anchor()
        hotel = HotelCandidate(place=self.other, deep_link="https://www.amap.com/search")
        route = RouteOption(mode="bus", origin=self.place, destination=self.other, duration_min=15,
                            source=self.src, deep_link="https://www.amap.com/search")
        variant = engine.finalize("bus", engine.route(engine.hotel(anchor, hotel), route))
        self.assertIsNone(variant.nodes[1].cost_range)
        self.assertEqual({item.trigger for item in evidence_requests(variant)},
                         {"hotel_rank", "hotel_feasibility", "transfer_risk"})
        self.assertEqual(variant.nodes[0].latest_arrival, request.arrive_by)

    def test_registry_and_structured_tool_boundary(self):
        clients = ReadClients(self.settings)
        maps = Maps(clients, self.settings)
        tools = registry(self.settings, maps, Schedules(self.settings, clients, maps), Rag(self.settings))
        self.assertEqual({mode for mode, config in self.settings.modes.items() if config["kind"] == "scheduled"},
                         {"rail", "flight"})
        args = EngineArgs(action="anchor", request=self.request, profile="compact", now=self.now)
        self.assertEqual(tools["reverse_plan_step"].invoke(args.model_dump()).nodes[0].latest_arrival,
                         self.request.arrive_by)
        result = asyncio.run(Planner(self.settings, tools).run(" ")) if not self.settings.openai_key else None
        if result:
            self.assertEqual(result.status, "needs_input")

    def test_seed_counts_and_provenance(self):
        docs = [Document.model_validate_json(line) for line in SEED_PATH.read_text(encoding="utf-8").splitlines()]
        for trigger in ("hotel_rank", "hotel_feasibility", "transfer_risk"):
            self.assertEqual(sum(doc.trigger == trigger for doc in docs), 10)
        self.assertEqual(len({doc.id for doc in docs}), 30)

    def test_graph_joins_the_two_profiles(self):
        clients = ReadClients(self.settings)
        maps = Maps(clients, self.settings)
        places = {"A": self.place, "B": self.other}

        async def lookup(place):
            return ToolResult(status="ok", data=[places[place.text]])

        route = RouteOption(mode="taxi", origin=self.place, destination=self.other, source=self.src,
                            duration_min=12, deep_link="https://www.amap.com/search")
        maps.resolve = lookup
        maps.routes = AsyncMock(return_value=ToolResult(status="ok", data=[route]))
        tools = registry(self.settings, maps, Schedules(self.settings, clients, maps), Rag(self.settings))
        draft = PlanRequestDraft(origin=PlaceHint(text="A"), destination=PlaceHint(text="B"),
                                 arrival_date=(self.now + timedelta(days=2)).date(), arrival_clock="12:00",
                                 transport=Transport(allowed_modes=("taxi",)))
        result = asyncio.run(Planner(self.settings, tools).run(draft))
        self.assertEqual({variant.profile for variant in result.variants}, {"conservative", "compact"})
        self.assertGreater(result.comparison[0].departure_delta_minutes, 0)
        self.assertEqual(maps.routes.await_count, 1)


if __name__ == "__main__":
    unittest.main()
