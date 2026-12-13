import asyncio
import os
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from reverse_trip.cli import plan
from reverse_trip.models import PlaceHint, PlanRequest, PlanRequestDraft, PlanResult
from reverse_trip.services.config import Settings
from reverse_trip.services.mcp import ProviderError, RailConnection, ReadClients
from reverse_trip.services.replay import Replay
from reverse_trip.tools.maps import MapPick, Maps, PlaceSuggestion, cached_suggestions


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    rail = (RailConnection(settings.config["sources"]["rail"]["timeout"], use_proxy=settings.use_cn_proxy)
            if settings.plan_data_mode == "live" else None)
    app.state.rail_connection = rail
    app.state.rail_probe = None
    try:
        if rail is not None:
            await rail.warmup()
        elif os.getenv("PLAN_RAIL_PROBE") == "1":
            from api.rail_probe import run_rail_probe

            app.state.rail_probe = await run_rail_probe(settings)
        yield
    finally:
        if rail is not None:
            await rail.close()


app = FastAPI(title="反向出行规划", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin for origin in ("http://localhost:5173", os.getenv("PLAN_WEB_ORIGIN")) if origin
    ],
    allow_origin_regex=r"http://(?:127\.0\.0\.1|localhost)(?::\d+)?",
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.get("/health")
def health():
    data = {"status": "ok", "data_mode": Settings().plan_data_mode}
    if probe := getattr(app.state, "rail_probe", None):
        from api.rail_probe import probe_memory

        data.update(rail_probe=probe, memory=probe_memory())
    return data


@app.get("/examples")
def examples():
    settings = Settings()
    try:
        replay = Replay(settings.storage)
    except ValueError:
        replay = None
    return {"data_mode": settings.plan_data_mode, "modes": list(settings.modes),
            "recorded_at": replay.recorded_at if replay else None,
            "requests": replay.examples if replay else {}}


@app.get("/places/suggest")
async def suggest_places(response: Response,
                         q: Annotated[str, Query(min_length=2, max_length=80)],
                         city: Annotated[str | None, Query(max_length=40)] = None,
                         kind: Literal["place", "hotel"] = "place") -> list[PlaceSuggestion]:
    keyword = q.strip()
    if len(keyword) < 2:
        return []
    settings = Settings()
    if settings.plan_data_mode == "cache":
        try:
            replay = Replay(settings.storage)
        except ValueError:
            return []
        return cached_suggestions(replay, keyword, city, kind == "hotel")
    try:
        return await Maps(ReadClients(settings), settings).suggest(keyword, city, hotel=kind == "hotel")
    except ProviderError:
        response.status_code = 503
        return []


def live_maps():
    settings = Settings()
    if settings.plan_data_mode != "live":
        raise HTTPException(409, "地图选点和定位需要实时数据")
    if not settings.amap_key:
        raise HTTPException(503, "地图数据暂不可用")
    return Maps(ReadClients(settings), settings)


@app.get("/places/map")
async def map_image(lon: Annotated[float, Query(ge=-180, le=180)], lat: Annotated[float, Query(ge=-85, le=85)],
                    zoom: Annotated[int, Query(ge=3, le=17)]):
    try:
        image, media_type = await live_maps().static_map((lon, lat), zoom)
    except ProviderError:
        raise HTTPException(502, "暂时无法加载高德地图") from None
    return Response(image, media_type=media_type, headers={"Cache-Control": "private, max-age=120"})


@app.post("/places/point")
async def map_point(pick: MapPick) -> PlaceHint:
    try:
        place = await live_maps().place_at(pick.coordinates, system=pick.system, exact=pick.exact)
    except ProviderError:
        raise HTTPException(502, "没有查到该点的地址，请重新选点或输入地点") from None
    return PlaceHint(text=place.name, city=place.city, exact=pick.exact,
                     coordinates=tuple(map(float, place.coordinates.split(","))))


async def wait_for_disconnect(connection: Request):
    while (await connection.receive())["type"] != "http.disconnect":
        pass


@app.post("/plan")
async def create_plan(request: PlanRequest | PlanRequestDraft, response: Response, connection: Request) -> PlanResult:
    settings = Settings()
    response.headers["X-Plan-Data-Mode"] = settings.plan_data_mode
    rail = getattr(connection.app.state, "rail_connection", None)
    work = asyncio.create_task(plan(request, settings, rail_connection=rail))
    disconnect = asyncio.create_task(wait_for_disconnect(connection))
    try:
        await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return work.result()
        raise HTTPException(499, "规划已取消")
    finally:
        for task in (work, disconnect):
            task.cancel()
        await asyncio.gather(work, disconnect, return_exceptions=True)
