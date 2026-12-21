"""Settings, read from ~/.config/skydive-lab/config.json and the environment."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("SKYDIVE_LAB_CONFIG", "~/.config/skydive-lab/config.json")).expanduser()
EXPORT_DIR = Path(os.environ.get("SKYDIVE_LAB_EXPORTS", "~/Downloads")).expanduser()
DATA_DIR = Path(os.environ.get("SKYDIVE_LAB_DATA", "~/Library/Application Support/skydive-lab")).expanduser()


@dataclass
class Config:
    netem_url: str = ""  # e.g. http://192.168.1.251:8777; required
    netem_token: str = ""
    listen: str = "127.0.0.1"
    port: int = 8770
    # Processes whose sockets count as "Skydive" for destination autodetection.
    skydive_process_pattern: str = r"Skydive\.app|ChatGPT\.app|SkyComputerUse|Codex Computer Use"
    ping_interval_s: float = 0.1
    tts_voice: str = ""  # macOS voice for the audio test ("" = system default); see `say -v '?'`

    @classmethod
    def load(cls) -> "Config":
        data = {}
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text())
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        cfg.netem_url = os.environ.get("SKYDIVE_NETEM_URL", cfg.netem_url).rstrip("/")
        cfg.netem_token = os.environ.get("SKYDIVE_NETEM_TOKEN", cfg.netem_token)
        return cfg
