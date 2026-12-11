import asyncio
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker

from reverse_trip import cli
from reverse_trip.models import (EvidenceResult, HotelCandidate, HotelVisit, Money, Place, PlaceHint,
                                 PlanRequestDraft, PlanResult, RouteOption, ScheduledService, Source,
                                 ToolResult, Transport)
from reverse_trip.services.config import Settings
from reverse_trip.services.mcp import ReadClients
from reverse_trip.services.presentation import itinerary_key
from reverse_trip.tools.maps import Maps
from reverse_trip.tools.schedules import Hub, Schedules


class CliAcceptanceTests(unittest.TestCase):
    """Simulate the data boundary only. The CLI, graph, engine and renderers are real."""

    def setUp(self):
        self.settings = Settings()
        self.settings.plan_data_mode = "live"
        self.settings.amap_key = None
        self.settings.openai_key = None
        self.settings.flight_key = "mock-test-only"
        self.anchor = (datetime.now(self.settings.zone) + timedelta(days=3)).replace(hour=10, minute=30,
                                                                                   second=0, microsecond=0)
        self.places = {}
        for name, city in (("mock-area-origin", "甲市"), ("mock-hospital-entrance", "甲市"),
                           ("mock-park", "乙市"), ("mock-hotel", "乙市"), ("mock-flight-target", "丙市"),
                           ("mock-rail-origin", "甲市"), ("mock-rail-target", "乙市"),
                           ("mock-airport-origin", "甲市"), ("mock-airport-target", "丙市")):
            self.places[name] = Place(id=name, name=name, city=city, city_code=city, coordinates="0,0",
                                      timezone=self.settings.zone.key, precision="area_estimate" if "area" in name else "exact",
                                      source=self.provenance("mock-map", "poi", name))

    def provenance(self, provider, method, item):
        return Source(provider=provider, tool=method, record_id=item, retrieved_at=self.anchor - timedelta(days=3))

    def run_case(self, mode, *, no_services=False, provider_unavailable=False, overnight_wait=False, quote_missing=False,
                 compare_hubs=False, timeout_at_second_hub=False):
        target = {"rail": "mock-park", "local": "mock-hospital-entrance", "flight": "mock-flight-target"}[mode]
        allowed = ("bus", "metro", "taxi") if mode == "local" else (mode, "walk")
        if compare_hubs:
            allowed += ("metro",)
        if timeout_at_second_hub:
            self.settings.config["deadline_seconds"] = 1.5
        draft = PlanRequestDraft(origin=PlaceHint(text="mock-area-origin"), destination=PlaceHint(text=target),
                                 arrival_date=self.anchor.date(), arrival_clock="10:30",
                                 transport=Transport(allowed_modes=allowed, preferred_modes=() if mode == "local" else (mode,)),
                                 hotel=HotelVisit(purpose="drop_bags") if mode == "rail" else None)

        async def resolve(_maps, hint):
            return ToolResult(status="ok", data=[self.places[hint.text]])

        async def hotel(_maps, near, configured=None, radius_m=5000, limit=3):
            item = HotelCandidate(place=self.places["mock-hotel"], rating=Decimal("4.6"), distance_m=400,
                                  room_price=None, deep_link="https://example.invalid/mock-hotel")
            return ToolResult(status="ok", data=[item])

        async def routes(_maps, origin, destination, modes, arrive_by):
            if timeout_at_second_hub and origin.id == "mock-alternate":
                await asyncio.Future()
            options = []
            for route_mode in modes:
                fare = {"bus": "2.00", "metro": "4.50", "walk": "0"}.get(route_mode)
                fare = Money(low=Decimal(fare), high=Decimal(fare)) if fare is not None else None
                options.append(RouteOption(mode=route_mode, origin=origin, destination=destination, duration_min=18,
                                           cost=fare, time_verified=False,
                                           source=self.provenance("mock-map", "route", route_mode),
                                           deep_link="https://example.invalid/mock-map"))
            return ToolResult(status="ok", data=options)

        async def hubs(_schedules, place, modes, override=None):
            endpoint = "origin" if place.city == "甲市" else "target"
            kind = "rail" if modes == ("rail",) else "airport"
            code = (kind + endpoint).upper()
            hub = Hub(code=code, place=self.places[f"mock-{kind}-{endpoint}"], kind=kind)
            candidates = [hub]
            if compare_hubs and endpoint == "target":
                second = hub.place.model_copy(update={"id": "mock-alternate", "name": "mock-alternate"})
                candidates.append(Hub(code="ALT", place=second, kind=kind))
            return ToolResult(status="ok", data=candidates)

        async def services(_schedules, origin, destination, service_date):
            # Force the graph to query the prior day before it can find the overnight service.
            departure = self.anchor.replace(hour=22, minute=45) - timedelta(days=1)
            if provider_unavailable:
                return ToolResult(status="unavailable", issues=(f"{mode}: fixture_provider_error",))
            if no_services or service_date != departure.date():
                return ToolResult(status="empty", data=[])
            label = "MOCK-RAIL" if mode == "rail" else "MOCK-FLIGHT"
            arrival = departure.replace(hour=23, minute=20) if overnight_wait else self.anchor.replace(hour=1, minute=20)
            service_id = f"{label}-{destination.code}" if compare_hubs else label
            service = ScheduledService(id=service_id, mode=mode, number=label, service_date=service_date,
                                       origin=origin.place, destination=destination.place, scheduled_departure=departure,
                                       scheduled_arrival=arrival, status="mock-计划",
                                       provider_forecast_arrival=arrival - timedelta(minutes=20) if mode == "flight" else None,
                                       fare=None if quote_missing else Money(low=Decimal("123.45"), high=Decimal("145.67")),
                                       fare_class=None if quote_missing else "mock-席别",
                                       availability=None if quote_missing else "mock-有票",
                                       source=self.provenance(f"mock-{mode}", "schedule", label),
                                       fare_source=None if quote_missing else self.provenance(f"mock-{mode}", "fare", label),
                                       deep_link="https://example.invalid/mock-schedule")
            return ToolResult(status="ok", data=[service])

        async def evidence(_rag, request):
            return EvidenceResult(node_ids=request.node_ids, status="no_evidence")

        def fail_network(*args, **kwargs):
            raise AssertionError("contract test attempted a real provider call")

        payloads = {}
        with TemporaryDirectory() as tmp:
            request = Path(tmp) / "request.json"
            request.write_text(draft.model_dump_json(), encoding="utf-8")
            with (patch.object(cli, "Settings", return_value=self.settings),
                  patch.object(Maps, "resolve", resolve), patch.object(Maps, "hotels", hotel),
                  patch.object(Maps, "routes", routes), patch.object(Schedules, "hubs", hubs),
                  patch.object(Schedules, "rail", services), patch.object(Schedules, "flights", services),
                  patch.object(cli.Rag, "retrieve", evidence), patch.object(ReadClients, "call", fail_network)):
                for fmt in ("json", "text"):
                    argv = ["reverse-trip", "plan", "--request", str(request), "--format", fmt]
                    with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(cli.main(), 3 if no_services or provider_unavailable else 0)
                        payloads[fmt] = output.getvalue()
        validator = Draft202012Validator(PlanResult.model_json_schema(mode="serialization"), format_checker=FormatChecker())
        validator.validate(json.loads(payloads["json"]))
        return PlanResult.model_validate_json(payloads["json"]), payloads["text"]

    def assert_traceable(self, result, text):
        self.assertIn("双方案对比", text)
        self.assertIn("单段", text)
        self.assertIn("累计", text)
        self.assertIn("来源", text)
        self.assertIn("片区/地标估算", text)
        for variant in result.variants:
            low = high = Decimal(0)
            unknown = []
            self.assertEqual(variant.nodes[0].latest_arrival, result.request.arrive_by)
            self.assertEqual(variant.nodes[-1].latest_arrival, variant.latest_departure)
            previous = result.request.arrive_by
            for node in variant.nodes:
                self.assertLessEqual(node.latest_arrival, node.downstream_deadline)
                self.assertLessEqual(node.downstream_deadline, previous)
                self.assertTrue(node.source)
                self.assertTrue(all(item.retrieved_at.utcoffset() is not None for item in node.source))
                self.assertIn(node.uncertainty.precision, ("exact", "area_estimate"))
                if node.cost_range is None:
                    unknown.append(node.id)
                else:
                    low += node.cost_range.low
                    high += node.cost_range.high
                self.assertEqual(node.accumulated_cost.known_low, low)
                self.assertEqual(node.accumulated_cost.known_high, high)
                self.assertEqual(node.accumulated_cost.unverified_node_ids, tuple(unknown))
                previous = node.latest_arrival

    def test_b_same_city_bus_metro_and_unverified_taxi(self):
        result, text = self.run_case("local")
        self.assert_traceable(result, text)
        self.assertEqual({v.mode for v in result.variants}, {"bus", "metro", "taxi"})
        self.assertEqual(len(result.variants), 6)
        for variant in result.variants:
            node = variant.nodes[-1]
            self.assertEqual(node.status, "conditional")
            self.assertIn("duration_time_basis_unverified", node.uncertainty.flags)
            if variant.mode == "taxi":
                self.assertIsNone(node.cost_range)
                self.assertIn(node.id, node.accumulated_cost.unverified_node_ids)
                self.assertIn("wait_time_unknown", node.uncertainty.flags)
                self.assertEqual(node.pickup_wait_buffer_minutes, 5 if variant.profile == "conservative" else 0)
            else:
                self.assertGreater(node.cost_range.low, 0)
                self.assertEqual(node.source[0].provider, "mock-map")
                self.assertIn("operating_window_unverified", node.uncertainty.flags)
        self.assertIn("单段 未核实", text)
        self.assertIn("累计 未核实", text)
        self.assertIn("有条件　耗时为查询时刻路况估算，非目标时刻", text)

    def test_different_arrival_hubs_and_connector_modes_survive_ranking(self):
        result, _ = self.run_case("rail", compare_hubs=True)
        pairs = {(*itinerary_key(variant)[2:], variant.profile) for variant in result.variants}
        self.assertEqual(pairs, {(hub, mode, profile) for hub in ("mock-rail-target", "mock-alternate")
                                 for mode in ("walk", "metro") for profile in ("conservative", "compact")})

    def test_timeout_keeps_earlier_hub_itineraries(self):
        result, _ = self.run_case("rail", compare_hubs=True, timeout_at_second_hub=True)
        self.assertEqual(result.status, "partial")
        self.assertTrue(result.request)
        self.assertTrue(result.variants)
        self.assertEqual({itinerary_key(variant)[2] for variant in result.variants}, {"mock-rail-target"})
        self.assertIn("部分查询超时，已保留完成的方案", result.issues)

    def test_a_hotel_before_destination_and_overnight_rail(self):
        result, text = self.run_case("rail")
        self.assert_traceable(result, text)
        self.assertEqual(len(result.variants), 2)
        for variant in result.variants:
            layers = [node.layer for node in variant.nodes]
            self.assertLess(layers.index("hotel"), layers.index("scheduled"))
            hotel = next(node for node in variant.nodes if node.hotel)
            self.assertEqual(hotel.evidence_status["hotel_feasibility"], "no_evidence")
            self.assertEqual(hotel.status, "conditional")
            self.assertEqual(hotel.presentation.duration_basis, "assumed")
            self.assertEqual(hotel.presentation.hotel_role, "day_stop")
            wait = next(node for node in variant.nodes if node.layer == "wait")
            if variant.profile == "compact":
                self.assertIn("受同一班次约束，紧凑方案压缩酒店停靠后车站等待相应增加", wait.presentation.notes)
            else:
                self.assertIsNone(wait.presentation)
            service = next(node.service for node in variant.nodes if node.service)
            self.assertLess(service.scheduled_departure.date(), service.scheduled_arrival.date())
        self.assertIn("房价 未核实", text)
        self.assertIn("有条件　酒店停靠待确认", text)
        self.assertIn("停靠时间按可寄存假设估算", text)
        self.assertIn("分钟（assumed，假设值）", text)
        self.assertIn("MOCK-RAIL", text)

    def test_output_notes_preserve_the_overnight_plan_and_transport_subtotal(self):
        snapshots = []
        present = cli.present

        def record_and_present(result):
            snapshots.append(result)
            return present(result)

        with patch.object(cli, "present", side_effect=record_and_present):
            presented, text = self.run_case("rail", overnight_wait=True)
        baseline = snapshots[0]
        self.assertEqual(presented.comparison, baseline.comparison)
        for before, after in zip(baseline.variants, presented.variants, strict=True):
            self.assertEqual(before.latest_departure, after.latest_departure)
            self.assertEqual(before.status, after.status)
            self.assertEqual(before.nodes, tuple(node.model_copy(update={"presentation": None}) for node in after.nodes))
            hotel = next(node for node in after.nodes if node.hotel)
            self.assertEqual(hotel.presentation.hotel_role, "overnight_stay")
        self.assertIn("酒店角色　过夜住宿", text)
        self.assertIn("跨日方案需过夜，住宿费用另计，当前累计费用不含过夜住宿", text)

    def test_c1_overnight_flight_and_quote(self):
        result, text = self.run_case("flight")
        self.assert_traceable(result, text)
        self.assertEqual(len(result.variants), 2)
        for variant in result.variants:
            node = next(node for node in variant.nodes if node.service)
            self.assertEqual(node.service.status, "mock-计划")
            self.assertEqual(node.service.fare_source.tool, "fare")
            self.assertLess(node.service.scheduled_departure.date(), node.service.scheduled_arrival.date())
            self.assertEqual(sum(step.layer == "terminal" for step in variant.nodes), 2)
            self.assertEqual(node.downstream_deadline, node.service.scheduled_arrival)
            self.assertIn("按计划到达推演；预测到达更早，若实际提前到达接驳缓冲更充裕", node.presentation.notes)
            wait = next(step for step in variant.nodes if step.layer == "wait")
            arrival_buffer = next(step for step in variant.nodes if step.layer == "terminal" and step.to_place == node.to_place)
            self.assertEqual(wait.presentation.title, "落地后额外等待")
            self.assertGreater(wait.planned_minutes, 0)
            self.assertEqual(wait.downstream_deadline, arrival_buffer.latest_arrival)
            self.assertEqual(wait.planned_minutes + arrival_buffer.planned_minutes,
                             int((arrival_buffer.downstream_deadline - node.downstream_deadline).total_seconds() / 60))
        self.assertIn("MOCK-FLIGHT", text)
        self.assertIn("落地后额外等待", text)

    def test_c1_missing_quote_preserves_schedule_and_labels_unknown_cost(self):
        result, text = self.run_case("flight", quote_missing=True)
        self.assert_traceable(result, text)
        self.assertEqual(len(result.variants), 2)
        for variant in result.variants:
            flight = next(node for node in variant.nodes if node.service)
            self.assertEqual(flight.service.status, "mock-计划")
            self.assertIsNone(flight.cost_range)
            self.assertIn(flight.id, variant.nodes[-1].accumulated_cost.unverified_node_ids)
        self.assertIn("票价未核实", text)

    def test_a_and_c1_no_service_still_serialize(self):
        for mode in ("rail", "flight"):
            with self.subTest(mode=mode):
                result, text = self.run_case(mode, no_services=True)
                self.assertEqual(result.status, "unavailable")
                self.assertEqual(result.variants, ())
                self.assertIn("未找到符合截止时间的班次", text)
                self.assertNotIn("可查询范围不完整", text)

    def test_unavailable_provider_does_not_claim_no_scheduled_service(self):
        result, text = self.run_case("rail", provider_unavailable=True)
        self.assertEqual(result.status, "unavailable")
        self.assertIn("可查询范围不完整", text)
        self.assertNotIn("未找到符合截止时间的班次", text)
