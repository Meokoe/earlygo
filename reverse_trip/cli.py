import argparse
import asyncio
import json
import sys
from datetime import date, datetime
from pathlib import Path

from httpx import AsyncClient

from reverse_trip.agents import Planner
from reverse_trip.models import PlanRequestDraft, PlanResult
from reverse_trip.rag import Rag, SEED_PATH
from reverse_trip.services.config import Settings
from reverse_trip.services.mcp import ProviderError, RailConnection, READ_TOOLS, ReadClients
from reverse_trip.services.presentation import present
from reverse_trip.services.replay import Replay, snapshot_time
from reverse_trip.services.render import render
from reverse_trip.tools import registry
from reverse_trip.tools.maps import Maps
from reverse_trip.tools.schedules import Schedules, rail_key, rail_seat


def arguments():
    parser = argparse.ArgumentParser(prog="reverse-trip", description="按到达时刻反向规划出行")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("text", nargs="?")
    plan.add_argument("--request", type=Path, help="Pydantic 请求 JSON 文件")
    plan.add_argument("--format", choices=("text", "json"), default="text")
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--date", type=date.fromisoformat)
    doctor.add_argument("--rail", nargs=2, metavar=("FROM", "TO"))
    doctor.add_argument("--flight", nargs=2, metavar=("IATA_FROM", "IATA_TO"))
    doctor.add_argument("--taxi", nargs=3, metavar=("CITY", "FROM", "TO"))
    ingest = commands.add_parser("rag-ingest")
    ingest.add_argument("--corpus", type=Path, default=SEED_PATH)
    commands.add_parser("rag-eval")
    args = parser.parse_args()
    if args.command == "plan" and bool(args.text) == bool(args.request):
        parser.error("请提供一段自然语言或使用 --request 文件")
    if args.command == "doctor" and (args.rail or args.flight) and args.date is None:
        parser.error("铁路或航班实测需要 --date YYYY-MM-DD")
    return args


async def rail_probe(args, clients):
    params = {"from_station": args.rail[0], "to_station": args.rail[1], "train_date": str(args.date)}
    tickets = await clients.call("rail", "query-tickets", params)
    fares = await clients.call("rail", "query-ticket-price", params)
    rows = tickets.get("trains", [])
    quotes = {rail_key(row, "train_code"): row for row in fares.get("data", [])}
    seen = set()
    matches = []
    for row in rows:
        if args.rail[0] not in (row.get("from_station"), row.get("from_station_code")) or args.rail[1] not in (
                row.get("to_station"), row.get("to_station_code")):
            continue
        key = rail_key(row, "train_no")
        if key in seen:
            continue
        seen.add(key)
        seat, stock, fare = rail_seat(row, quotes.get(key, {}))
        if fare is not None:
            matches.append({"train_number": row["train_no"], "from_station": row["from_station"],
                            "to_station": row["to_station"], "seat": seat, "available": stock, "fare": str(fare.low)})
    return {"service_date": str(args.date), "matched": len(matches), "first_match": matches[0] if matches else None}


async def inspect_provider(provider, clients):
    try:
        async with asyncio.timeout(10):
            async with clients.session(provider) as session:
                available = {tool.name for tool in (await session.list_tools()).tools}
                return {"status": "ok", "read_tools": sorted(available & READ_TOOLS[provider])}
    except ProviderError as error:
        return {"status": "unavailable", "reason": error.code}
    except Exception as error:
        return {"status": "unavailable", "reason": type(error).__name__}


async def doctor(args, clients, settings, maps, schedules):
    from reverse_trip.models import PlaceHint
    from reverse_trip.tools.schedules import Hub

    selected = {"rail": bool(args.rail), "flight": bool(args.flight),
                "amap": bool(args.flight or args.taxi)}
    providers = tuple(provider for provider, enabled in selected.items() if enabled or not any(selected.values()))
    checks = dict(zip(providers, await asyncio.gather(*(inspect_provider(provider, clients) for provider in providers))))
    if args.rail and checks["rail"]["status"] == "ok":
        try:
            async with clients.session("rail") as session:
                clients.rail = session
                checks["rail"]["probe"] = await rail_probe(args, clients)
        except ProviderError as error:
            checks["rail"]["probe_error"] = error.code
        finally:
            clients.rail = None
    if args.flight and checks["flight"]["status"] == "ok":
        airport_rows = await schedules.airport_index()
        hubs = []
        for code in args.flight:
            row = next((row for row in airport_rows if row["iata_code"] == code.upper()), None)
            if row:
                found = await maps.resolve(PlaceHint(text=row["name"], exact=True))
                if found.data:
                    hubs.append(Hub(code=row["iata_code"], kind="airport", place=found.data[0]))
        if len(hubs) == 2:
            result = await schedules.flights(*hubs, args.date)
            services = result.data or []
            checks["flight"]["probe"] = {"services": len(services), "with_status_and_fare": sum(
                bool(row.status and row.fare) for row in services), "issues": result.issues}
        else:
            checks["flight"]["probe_error"] = "机场坐标未核实"
    if args.taxi and checks["amap"]["status"] == "ok":
        city, first, last = args.taxi
        places = await asyncio.gather(*(maps.resolve(PlaceHint(text=name, city=city)) for name in (first, last)))
        if all(item.data for item in places):
            origin, destination = (item.data[0] for item in places)
            result = await maps.routes(origin, destination, ("taxi",), datetime.now(settings.zone))
            row = next(iter(result.data or ()), None)
            estimate, proof, issues = (row.cost, row.cost_source, result.issues) if row else (None, None, result.issues)
            checks["taxi"] = {"estimate": estimate.model_dump(mode="json") if estimate else None,
                              "source": proof.model_dump(mode="json") if proof else None,
                              "driving_seconds": row.provider_duration_seconds if row else None, "issues": issues}
        else:
            checks["taxi"] = {"probe_error": "起终点坐标未核实"}
    return checks


async def plan(request, settings, *, rail_connection=None):
    settings.replay = None
    if settings.plan_data_mode == "cache":
        if isinstance(request, str):
            return PlanResult(status="needs_input", issues=("回放模式需要结构化请求，请使用 --request",))
        try:
            settings.replay = Replay(settings.storage)
        except ValueError as error:
            return PlanResult(status="unavailable", issues=(str(error),))
    replay = settings.replay
    now = replay.recorded_at.astimezone(settings.zone) if replay else None
    token = snapshot_time.set(now)
    own_rail = rail_connection is None and replay is None
    if own_rail:
        rail_connection = RailConnection(settings.config["sources"]["rail"]["timeout"], use_proxy=settings.use_cn_proxy)
    try:
        clients = ReadClients(settings, rail_connection=rail_connection)
        async with AsyncClient(timeout=8, trust_env=settings.use_cn_proxy) as http:
            maps = Maps(clients, settings, http=http)
            schedules = Schedules(settings, clients, maps)
            rag = Rag(settings, offline=replay is not None)
            planner = Planner(settings, registry(settings, maps, schedules, rag), now=now)
            result = await planner.run(request)
        if replay and any("cache_miss" in issue for issue in result.issues):
            result = result.model_copy(update={"issues": (*result.issues, "回放没有覆盖这次查询，请使用验收样例或切换到真实数据")})
        return present(result)
    finally:
        snapshot_time.reset(token)
        if own_rail:
            await rail_connection.close()


async def run(args):
    settings = Settings()
    if args.command == "rag-ingest":
        return await Rag(settings).ingest(args.corpus)
    if args.command == "rag-eval":
        return await Rag(settings).evaluate()
    if args.command == "doctor":
        clients = ReadClients(settings)
        maps = Maps(clients, settings)
        schedules = Schedules(settings, clients, maps)
        return await doctor(args, clients, settings, maps, schedules)
    request = PlanRequestDraft.model_validate_json(args.request.read_text(encoding="utf-8-sig")) if args.request else args.text
    return await plan(request, settings)


def main():
    for io in (sys.stdout, sys.stderr):
        if hasattr(io, "reconfigure"):
            io.reconfigure(encoding="utf-8")
    args = arguments()
    try:
        result = asyncio.run(run(args))
    except (ValueError, OSError) as error:
        if args.command != "plan":
            print(str(error), file=sys.stderr)
            return 2
        result = PlanResult(status="needs_input", issues=(str(error),))
    if isinstance(result, PlanResult):
        print(result.model_dump_json(indent=2) if args.format == "json" else render(result))
        return {"ok": 0, "partial": 0, "needs_input": 2, "unavailable": 3}[result.status]
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
