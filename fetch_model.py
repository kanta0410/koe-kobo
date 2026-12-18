"""重みを fp16(半分の大きさ)にしながら受け取る。元の 4.5GB はディスクに置かない。

使い方: python fetch_model.py [保存先フォルダ]
"""
from __future__ import annotations

import json
import struct
import sys
import urllib.request
from pathlib import Path

import numpy as np

REPO = "Aratako/Irodori-TTS-v5-Small"
URL = f"https://huggingface.co/{REPO}/resolve/main/"
CHUNK = 8 * 1024 * 1024


def open_from(path: str, start: int = 0):
    headers = {"User-Agent": "voice-app"}
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.urlopen(urllib.request.Request(URL + path, headers=headers), timeout=60)


def read_exact(stream, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        part = stream.read(min(CHUNK, n - len(buf)))
        if not part:
            raise ConnectionError("途中で切れました")
        buf += part
    return bytes(buf)


def fetch(dest: Path, log=print) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("tokenizer/tokenizer.json", "tokenizer/tokenizer_config.json"):
        target = dest / name
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            with open_from(name) as r:
                target.write_bytes(r.read())
    out = dest / "model.safetensors"
    if out.exists():
        return out

    with open_from("model.safetensors") as r:
        head_len = struct.unpack("<Q", read_exact(r, 8))[0]
        header = json.loads(read_exact(r, head_len))
    meta = header.pop("__metadata__", {})
    items = sorted(header.items(), key=lambda kv: kv[1]["data_offsets"][0])

    new_header, offset = {"__metadata__": meta}, 0
    for name, info in items:
        begin, end = info["data_offsets"]
        half = info["dtype"] == "F32"
        size = (end - begin) // 2 if half else end - begin
        new_header[name] = {"dtype": "F16" if half else info["dtype"], "shape": info["shape"],
                            "data_offsets": [offset, offset + size]}
        offset += size
    blob = json.dumps(new_header, ensure_ascii=False).encode()
    blob += b" " * (-len(blob) % 8)

    # 途中まで書けていれば、次の重みから再開する
    part = out.with_suffix(".part")
    base = 8 + len(blob)
    have = part.stat().st_size - base if part.exists() else -1
    done = 0
    if have >= 0:
        for i, (name, _) in enumerate(items):
            if new_header[name]["data_offsets"][1] > have:
                break
            done = i + 1
    with open(part, "r+b" if done else "wb") as f:
        if done:
            f.truncate(base + new_header[items[done - 1][0]]["data_offsets"][1])
            f.seek(0, 2)
        else:
            f.write(struct.pack("<Q", len(blob)) + blob)
        if done == len(items):
            stream = None
        else:
            stream = open_from("model.safetensors", 8 + head_len + items[done][1]["data_offsets"][0])
        total, shown = items[-1][1]["data_offsets"][1], -1
        for name, info in items[done:]:
            begin, end = info["data_offsets"]
            raw = read_exact(stream, end - begin)
            if info["dtype"] == "F32":
                raw = np.frombuffer(raw, "<f4").astype("<f2").tobytes()
            f.write(raw)
            pct = end * 100 // total
            if pct // 5 != shown:
                shown = pct // 5
                log(f"{pct}%")
    part.replace(out)
    return out


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else here / "models" / "irodori"
    for attempt in range(1, 6):
        try:
            print(fetch(target, lambda s: print(s, flush=True)))
            break
        except (ConnectionError, OSError) as e:
            print(f"失敗 {attempt}/5: {e}", flush=True)
    else:
        sys.exit(1)
