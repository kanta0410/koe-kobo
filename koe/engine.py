"""音声を作る部分。画面・MCP はこの形だけを知っていればよい。

KOE_ENGINE=fake にすると、モデルなしで試験用の音(ピー音)を作る。
"""
import math
import os
import struct
import time
import wave
from pathlib import Path


class FakeEngine:
    name = "fake"

    def __init__(self, delay: float | None = None):
        self.delay = float(os.environ.get("KOE_FAKE_DELAY", "0.3")) if delay is None else delay

    def status(self) -> dict:
        return {"name": self.name, "ready": True, "message": "試験用の音を出します(本物の声ではありません)"}

    def synthesize(self, text: str, style: str, voice_dir: Path, out: Path, progress=None) -> None:
        for i in range(1, 5):
            time.sleep(self.delay / 4)
            if progress:
                progress(i / 4)
        rate, seconds = 24000, min(3.0, 0.3 + len(text) * 0.05)
        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"".join(
                struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / rate)))
                for i in range(int(rate * seconds))))


def get_engine():
    if os.environ.get("KOE_ENGINE") == "fake":
        return FakeEngine()
    from .irodori import IrodoriEngine  # 重い読み込みは使う時だけ
    return IrodoriEngine()
