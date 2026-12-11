import json
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path


snapshot_time = ContextVar("plan_snapshot_time", default=None)


class Replay:
    """Look up recorded provider responses by endpoint and original parameters."""

    def __init__(self, storage):
        path = storage / "regression-capture.json"
        if not path.exists():
            path = Path(__file__).parents[1] / "data" / "regression-capture.json"
        try:
            capture = json.loads(path.read_text(encoding="utf-8"))
            self.examples = capture["requests"]
            # Older captures used the original file's local write time as their only timestamp.
            self.recorded_at = (datetime.fromisoformat(capture["recorded_at"]) if "recorded_at" in capture
                                else datetime.fromtimestamp(path.stat().st_mtime, UTC))
            if self.recorded_at.utcoffset() is None:
                raise ValueError("录制时间需要时区")
            self.responses = {}
            hashed = capture.get("format_version") == 2
            for entries in capture["recording"].values():
                for key, responses in entries.items():
                    if hashed:
                        self.responses.setdefault(key, responses)
                        continue
                    endpoint, params = json.loads(key)
                    # Keep the first captured response when a provider call was repeated.
                    self.responses.setdefault(self.key(endpoint, params), {
                        **responses[0], "endpoint": endpoint, "city": (params or {}).get("city"),
                    })
        except (OSError, ValueError, IndexError, TypeError, KeyError, AttributeError):
            raise ValueError("无法读取回放录制文件 regression-capture.json，请检查数据目录") from None

    @staticmethod
    def key(endpoint, params):
        lookup = json.dumps([endpoint, params], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(lookup.encode("utf-8")).hexdigest()

    def response(self, endpoint, params=None):
        from reverse_trip.services.mcp import ProviderError

        record = self.responses.get(self.key(endpoint, params))
        if record is None:
            raise ProviderError(endpoint, "cache_miss")
        if "data" not in record:
            raise ProviderError(endpoint, "recorded_provider_error")
        return record["data"]
