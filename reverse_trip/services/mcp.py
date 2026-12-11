import ast
import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx2 as httpx
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED
from mcp_12306.services.station_service import StationService


# HTTP clients log full URLs at INFO, including provider query-string credentials.
for logger_name in ("httpx", "httpx2"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)


READ_TOOLS = {
    "amap": frozenset({"maps_geo", "maps_text_search", "maps_around_search",
                       "maps_search_detail", "maps_direction_walking",
                       "maps_direction_driving", "maps_direction_transit_integrated"}),
    "taxi": frozenset({"get_taxi_service"}),
    "rail": frozenset({"search-stations", "query-tickets", "query-ticket-price"}),
    "flight": frozenset({"searchFlightsByDepArr", "getFlightPriceByCities"}),
}


class ProviderError(RuntimeError):
    def __init__(self, provider, code, retryable=False):
        super().__init__(f"{provider}: {code}")
        self.code = code
        self.retryable = retryable


def unpack(result, provider, name=None):
    data = result.structured_content
    if data is None:
        text = next((part.text for part in result.content if part.type == "text"), "")
        # VariFlight wraps a Python-literal payload in these tool-specific text prefixes.
        if provider == "flight" and text.startswith(("Flight search results: ", "Flight prices: ")):
            try:
                data = ast.literal_eval(text.partition(": ")[2])
            except (SyntaxError, TypeError, ValueError):
                raise ProviderError(provider, "unstructured_response") from None
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                code = "auth_required" if "unauthoriz" in text.lower() else "unstructured_response"
                raise ProviderError(provider, code) from None
    if result.is_error:
        raise ProviderError(provider, "tool_error")
    if isinstance(data, dict):
        if set(data) == {"result"} and isinstance(data["result"], (dict, list)):
            data = data["result"]
        if provider == "flight" and isinstance(data, dict) and "code" in data and str(data["code"]) != "200":
            code = str(data["code"])
            raise ProviderError(provider, f"upstream_http_{code}" if code.isdecimal() else "upstream_query_failed")
        if isinstance(data, dict) and (data.get("status") == "0" or data.get("success") is False):
            if (provider == "rail" and name == "search-stations"
                    and data.get("error") == "未找到匹配的车站" and data.get("stations") == []):
                return {"stations": []}
            code = str(data.get("infocode", "upstream_query_failed"))
            raise ProviderError(provider, "auth_required" if code == "10001" else code,
                                retryable=code in {"10004", "10016", "10020"})
    return data


def _stream_pair(streams):
    # MCP SDK 2.3 returns (reader, writer); older HTTP transports also returned session ID access.
    streams = tuple(streams)
    if len(streams) == 2:
        return streams
    if len(streams) == 3:
        reader, writer, _ = streams
        return reader, writer
    raise ValueError("Unexpected MCP HTTP transport result length")


def _transport_cause(error):
    while isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


@asynccontextmanager
async def _rail_session(timeout=None, *, use_proxy=False):
    command = Path(sys.executable).with_name("mcp-server-12306.exe" if sys.platform == "win32" else "mcp-server-12306")
    if not command.exists():
        raise ProviderError("rail", "client_missing")
    env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if not use_proxy:
        # Scope the override to the 12306 subprocess, leaving the system proxy alone.
        env["NO_PROXY"] = "12306.cn,kyfw.12306.cn"
    async with stdio_client(StdioServerParameters(command=str(command), env=env)) as streams:
        async with ClientSession(*streams) as session:
            async with asyncio.timeout(timeout):
                await session.initialize()
            yield session


class RailConnection:
    """Own the stdio transport and its SDK task groups in the same task."""

    def __init__(self, timeout, *, use_proxy=False):
        self.timeout = timeout
        self.use_proxy = use_proxy
        self.limit = asyncio.Semaphore(1)
        self._task = None
        self._ready = None
        self._stop = None
        self._station_index = None
        self._station_lock = asyncio.Lock()

    async def _load_stations(self):
        if self._station_index is None:
            async with self._station_lock:
                if self._station_index is None:
                    index = StationService()
                    try:
                        await index.load_stations()
                    except (OSError, UnicodeError):
                        pass  # Fall back to the MCP tool if the local catalog is unreadable.
                    self._station_index = index
        return self._station_index

    async def search_stations(self, params):
        query, limit = params.get("query"), params.get("limit", 10)
        if not isinstance(query, str) or not query.strip() or type(limit) is not int or limit < 1:
            return None  # Let the provider validate unsupported input.
        index = await self._load_stations()
        if not index.stations:
            return None
        result = await index.search_stations(query, limit)
        stations = [vars(station).copy() for station in result.stations]
        return {"success": True, "count": len(stations), "stations": stations} if stations else {"stations": []}

    async def _run(self, ready, stop):
        try:
            async with _rail_session(self.timeout, use_proxy=self.use_proxy) as session:
                ready.set_result(session)
                await stop.wait()
        except Exception as exc:
            error = _transport_cause(exc)
            if not ready.done():
                ready.set_result(error if isinstance(error, ProviderError)
                                 else ProviderError("rail", "timeout" if isinstance(error, TimeoutError)
                                                    else type(error).__name__))
        finally:
            if not ready.done():
                ready.cancel()

    async def get(self):
        if self._task is None or self._task.done():
            self._ready = asyncio.get_running_loop().create_future()
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self._run(self._ready, self._stop))
        session = await asyncio.shield(self._ready)
        if isinstance(session, ProviderError):
            raise session from None
        return session

    async def warmup(self):
        try:
            async with asyncio.timeout(self.timeout):
                await asyncio.gather(self.get(), self._load_stations())
        except (ProviderError, TimeoutError):
            # Local and flight plans can run while the rail provider is unavailable.
            return

    async def close(self):
        if self._task is not None:
            self._stop.set()
            await asyncio.shield(self._task)


class ReadClients:
    def __init__(self, settings, rail_session=None, *, rail_connection=None):
        self.settings = settings
        self.rail = rail_session
        self.rail_connection = rail_connection
        self.calls = 0
        self.limits = dict.fromkeys(READ_TOOLS)
        for provider in self.limits:
            self.limits[provider] = asyncio.Semaphore(2 if provider == "amap" else 1)
        if rail_connection is not None:
            self.limits["rail"] = rail_connection.limit

    @asynccontextmanager
    async def session(self, provider):
        if provider == "rail":
            if self.rail is not None:
                yield self.rail
                return
            if self.rail_connection is not None:
                yield await self.rail_connection.get()
                return
            async with _rail_session(use_proxy=self.settings.use_cn_proxy) as session:
                yield session
            return

        headers = {}
        if provider in {"amap", "taxi"}:
            key = self.settings.amap_key
            if not key:
                raise ProviderError(provider, "auth_required")
            path = "/mcp" if provider == "amap" else "/rest/amap_car/dev/mcp"
            url = httpx.URL(f"https://mcp.amap.com{path}", params={"key": key})
        else:
            if not self.settings.flight_key:
                raise ProviderError(provider, "auth_required")
            url = httpx.URL("https://ai.variflight.com/servers/aviation/mcp")
            headers["X-API-Key"] = self.settings.flight_key

        async with httpx.AsyncClient(headers=headers, trust_env=self.settings.use_cn_proxy or provider == "flight") as http:
            async with streamable_http_client(str(url), http_client=http) as streams:
                async with ClientSession(*_stream_pair(streams)) as session:
                    await session.initialize()
                    yield session

    async def call(self, provider, name, params):
        if name not in READ_TOOLS[provider]:
            raise ProviderError(provider, "tool_not_allowlisted")
        if self.settings.replay is not None:
            return self.settings.replay.response(f"mcp:{provider}:{name}", params)
        if provider == "rail" and name == "search-stations" and self.rail_connection is not None:
            stations = await self.rail_connection.search_stations(params)
            if stations is not None:
                return stations
        spec = self.settings.config["sources"]["amap" if provider == "taxi" else provider]
        async with self.limits[provider]:
            for attempt in range(2):
                if self.calls >= self.settings.config["max_calls"]:
                    raise ProviderError(provider, "call_budget_exhausted")
                self.calls += 1
                try:
                    async with asyncio.timeout(spec["timeout"]):
                        async with self.session(provider) as session:
                            result = await session.call_tool(name, params)
                        # Decode after the SDK closes its task groups, which wrap exceptions raised inside.
                        return unpack(result, provider, name)
                except TimeoutError:
                    # The 12306 server already retries its HTTP request internally.
                    error = ProviderError(provider, "timeout", retryable=provider != "rail")
                except ProviderError as exc:
                    error = exc
                except Exception as exc:
                    # Transport error messages can contain credential-bearing URLs.
                    exc = _transport_cause(exc)
                    closed = isinstance(exc, (BrokenResourceError, ClosedResourceError, EndOfStream)) or (
                        isinstance(exc, MCPError) and exc.code == CONNECTION_CLOSED)
                    if provider == "rail" and self.rail_connection is not None and closed:
                        await self.rail_connection.close()
                        error = ProviderError(provider, "connection_closed", retryable=True)
                    else:
                        error = exc if isinstance(exc, ProviderError) else ProviderError(provider, type(exc).__name__)
                if attempt or not error.retryable:
                    raise error from None
                await asyncio.sleep(0.5)


def choose_link(candidate, fallback, domains):
    """Accept public provider links from tool data; use a documented search otherwise."""
    if isinstance(candidate, str) and candidate:
        url = urlsplit(candidate)
        if url.scheme == "https" and url.hostname and not url.username and any(
            url.hostname == domain or url.hostname.endswith(f".{domain}") for domain in domains
        ):
            return candidate, "native"
    return fallback, "search_fallback"
