import os
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


class Settings:
    def __init__(self):
        load_dotenv(Path.cwd() / ".env")
        path = Path(__file__).parents[1] / "config" / "planning.toml"
        with path.open("rb") as stream:
            self.config = tomllib.load(stream)
        self.modes = self.config["modes"]
        self.aliases = {name: name for name in self.modes}
        for name, mode in self.modes.items():
            self.aliases.update(dict.fromkeys(mode["aliases"], name))
        self.zone = ZoneInfo(self.config["timezone"])
        self.amap_key = os.getenv("AMAP_API_KEY")
        self.flight_key = os.getenv("VARIFLIGHT_API_KEY")
        self.openai_key = os.getenv("OPENAI_API_KEY")
        self.use_cn_proxy = os.getenv("PLAN_CN_USE_PROXY", "0") == "1"
        self.storage = Path(os.getenv("REVERSE_TRIP_DATA", ".reverse-trip"))
        self.plan_data_mode = os.getenv("PLAN_DATA_MODE", "cache")
        if self.plan_data_mode not in {"cache", "live"}:
            raise ValueError("PLAN_DATA_MODE 取值为 cache 或 live")
        self.replay = None

    def normalize_mode(self, value):
        name = value.strip().lower()
        if name not in self.aliases:
            raise ValueError(f"未注册的交通方式：{value}")
        return self.aliases[name]
