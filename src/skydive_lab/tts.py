"""Spoken word clips for the audio reaction test, rendered with macOS ``say``.

Clips are cached on disk, one WAV per word, so each word is synthesised once.
The word bank is rendered in the background when the console starts.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger(__name__)

# Concrete, unambiguous nouns. No number-like words, so the only number in the
# stream is the cue.
WORDS = """
anchor apple arrow badge basket beacon blanket bottle bridge bucket button cabin
camera candle canyon carpet castle cherry circus closet cloud coffee compass copper
cotton crystal curtain desert diamond dragon engine falcon feather fiddle forest
fountain garden garlic glacier glove granite guitar hammer harbor helmet honey island
jacket jungle kettle ladder lantern lemon lizard magnet maple marble meadow mirror
monkey mountain muffin needle nickel noodle ocean orange orchard paddle palace panda
parrot pebble pencil pepper pillow pirate planet pocket potato puzzle rabbit radio
rainbow ribbon river rocket saddle salmon sandal scarf shadow shovel silver spider
spoon squirrel statue sugar summer sunset table teapot thunder ticket tiger timber
tomato tower tractor trumpet tulip tunnel turtle umbrella valley velvet violin wagon
walnut wallet window winter wizard yogurt zebra basil bronze cactus chalk cider comet
cradle denim ember fabric fossil goblet harvest hazel igloo jasmine kayak lagoon
lobster mango meteor mitten nectar oyster pigeon quartz raven saffron sapphire
spinach thistle velcro walrus willow
""".split()

_TEXT = re.compile(r"^(?:[a-z]{2,16}|\d{1,4})$")


class Speech:
    def __init__(self, cache_dir: Path, voice: str = ""):
        self.voice = voice
        self.dir = cache_dir / (voice or "default")
        self.dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    @staticmethod
    def valid(text: str) -> bool:
        return bool(_TEXT.match(text))

    def cached(self) -> int:
        return sum(1 for w in WORDS if (self.dir / f"{w}.wav").exists())

    def clip(self, text: str) -> Path:
        """Path to a WAV of ``text`` spoken, rendering it first if needed."""
        if not self.valid(text):
            raise ValueError("Only single lowercase words or numbers up to 4 digits")
        path = self.dir / f"{text}.wav"
        if path.exists():
            return path
        with self._guard:
            lock = self._locks.setdefault(text, threading.Lock())
        with lock:
            if not path.exists():
                tmp = path.with_suffix(".tmp.wav")
                cmd = ["say", "-o", str(tmp), "--file-format=WAVE", "--data-format=LEI16@22050"]
                if self.voice:
                    cmd += ["-v", self.voice]
                subprocess.run(cmd + ["--", text], check=True, timeout=30, capture_output=True)
                tmp.replace(path)
        return path

    def warm(self, workers: int = 6) -> None:
        """Render the whole word bank in the background."""
        def run():
            missing = [w for w in WORDS if not (self.dir / f"{w}.wav").exists()]
            if not missing:
                return
            log.info("Rendering %d spoken words for the audio test", len(missing))
            with ThreadPoolExecutor(workers) as pool:
                for w in missing:
                    pool.submit(self._safe_clip, w)
            log.info("Spoken word bank ready")

        threading.Thread(target=run, daemon=True, name="tts-warm").start()

    def _safe_clip(self, word: str) -> None:
        try:
            self.clip(word)
        except Exception as e:  # keep warming the rest
            log.warning("Could not render %r: %s", word, e)
