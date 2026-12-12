import html
import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api import app
from reverse_trip.models import PlanResult
from reverse_trip.services.presentation import arrival_transfer
from web import app as legacy
from web.plan_display import departure_order


ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = Path(__file__).with_name("replay-a-costs.json")


def replay_a():
    with (
        patch.dict(os.environ, PLAN_DATA_MODE="cache", PLAN_RAIL_PROBE="0",
                   REVERSE_TRIP_DATA=str(ROOT / "reverse_trip" / "data")),
        patch.object(httpx.HTTPTransport, "handle_request", side_effect=AssertionError("External HTTP request")),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=AssertionError("External HTTP request")),
        TestClient(app) as client,
    ):
        examples = client.get("/examples").raise_for_status().json()
        response = client.post("/plan", json=examples["requests"]["A"]).raise_for_status()
        if response.headers["X-Plan-Data-Mode"] != "cache":
            raise AssertionError("A must use replay data")
        return examples["recorded_at"], PlanResult.model_validate(response.json())


def amount_in(markup, pattern):
    match = re.search(pattern, markup)
    return html.unescape(match[1]) if match else None


def legacy_card(variant):
    with patch.object(legacy.st, "markdown") as markdown:
        legacy.timeline(variant, variant.profile)
    markup = markdown.call_args.args[0]
    costs = re.findall(r'<div class="cost-line">(.*?)</div>', markup)
    service, connector = arrival_transfer(variant)
    hotel = next(node.hotel.place.name for node in variant.nodes if node.hotel)
    node_keys = {node.id: f"node-{index}" for index, node in enumerate(variant.nodes)}
    return {
        "profile": variant.profile,
        "latest_departure": variant.latest_departure.isoformat(),
        "service": service.number,
        "arrival_hub": service.destination.name,
        "arrival_connector": connector.label,
        "hotel": hotel,
        "total": amount_in(markup, r"行程费用</span><b>(.*?)</b>"),
        "total_unverified_count": len(variant.nodes[-1].accumulated_cost.unverified_node_ids),
        "nodes": [
            {
                "layer": node.layer,
                "label": node.label,
                "cost_range": node.cost_range.model_dump(mode="json") if node.cost_range else None,
                "accumulated_cost": {
                    "known_low": str(node.accumulated_cost.known_low),
                    "known_high": str(node.accumulated_cost.known_high),
                    "unverified_node_ids": [node_keys[key] for key in node.accumulated_cost.unverified_node_ids],
                },
                "segment": amount_in(cost, r"单段 <b>(.*?)</b>"),
                "cumulative": amount_in(cost, r"累计 <b>(.*?)</b>"),
                "unverified_count": len(cumulative.unverified_node_ids),
            }
            for (node, cumulative), cost in zip(departure_order(variant.nodes), costs, strict=True)
        ],
    }


def replay_cost_snapshot():
    recorded_at, result = replay_a()
    return {
        "recorded_at": recorded_at,
        "variants": sorted(
            (legacy_card(variant) for variant in result.variants),
            key=lambda card: (card["hotel"], card["profile"], card["service"], card["latest_departure"]),
        ),
    }


class ReplayCostSnapshotTests(unittest.TestCase):
    def test_a_matches_legacy_cost_snapshot(self):
        expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        actual = replay_cost_snapshot()
        self.assertEqual(actual["recorded_at"], expected["recorded_at"])
        self.assertEqual(len(actual["variants"]), 6)
        self.assertEqual(sum(len(card["nodes"]) for card in actual["variants"]), 54)
        for observed, fixed in zip(actual["variants"], expected["variants"], strict=True):
            with self.subTest(profile=fixed["profile"], service=fixed["service"], hotel=fixed["hotel"]):
                self.assertEqual(observed, fixed)


if __name__ == "__main__":
    unittest.main()
