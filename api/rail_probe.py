import asyncio
import logging
from pathlib import Path

from reverse_trip.services.mcp import ProviderError, RailConnection, unpack


async def run_rail_probe(settings):
    rail = RailConnection(settings.config["sources"]["rail"]["timeout"], use_proxy=settings.use_cn_proxy)
    result = {"query": "福州", "stdio_initialized": False, "matches": 0}
    try:
        async with asyncio.timeout(30):
            session = await rail.get()
            result["stdio_initialized"] = True
            # Call the child directly so the in-process station index cannot satisfy the probe.
            reply = await session.call_tool("search-stations", {"query": result["query"], "limit": 5})
            stations = unpack(reply, "rail", "search-stations")["stations"]
            result["matches"] = len(stations)
            result["status"] = "passed" if stations else "no_matching_stations"
    except ProviderError as error:
        result.update(status="failed", detail=error.code)
    except Exception as error:
        result.update(status="failed", detail=type(error).__name__)
    finally:
        await rail.close()
    logging.getLogger("uvicorn.error").info("rail_probe %s", result)
    return result


def probe_memory():
    peak = None
    for path in ("/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"):
        try:
            peak = int(Path(path).read_text().strip())
        except (OSError, ValueError):
            continue
        break
    oom_kills = None
    try:
        events = dict(line.split() for line in Path("/sys/fs/cgroup/memory.events").read_text().splitlines())
        oom_kills = int(events["oom_kill"])
    except (OSError, KeyError, ValueError):
        pass
    return {"cgroup_peak_bytes": peak, "cgroup_oom_kills": oom_kills}
