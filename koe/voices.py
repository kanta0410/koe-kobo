"""声の置き場。voices/<名前>/ref.* (参照音声)と、あれば lora/(追加学習の結果)。"""
import json
import re
import shutil
from pathlib import Path

from . import paths

AUDIO_EXT = {".wav", ".m4a", ".mp3", ".flac", ".ogg", ".aac", ".mp4"}


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|.\x00-\x1f]', "", name).strip()[:40]
    if not cleaned:
        raise ValueError("声の名前を入れてください")
    return cleaned


def ref_of(folder: Path) -> Path | None:
    return next((p for p in sorted(folder.glob("ref.*")) if p.suffix.lower() in AUDIO_EXT), None)


def has_lora(folder: Path) -> bool:
    lora = folder / "lora"
    return (lora / "adapter_config.json").is_file() and (lora / "adapter_model.safetensors").is_file()


def list_voices() -> list[dict]:
    root = paths.voices_dir()
    if not root.is_dir():
        return []
    return [{"name": d.name, "lora": has_lora(d)}
            for d in sorted(root.iterdir()) if d.is_dir() and ref_of(d)]


def voice_dir(name: str) -> Path:
    folder = paths.voices_dir() / safe_name(name)
    if not ref_of(folder):
        raise ValueError(f"声が見つかりません: {name}")
    return folder


def add_voice(name: str, filename: str, data: bytes, consent: bool) -> dict:
    if consent is not True:
        raise ValueError("自分の声か、許可をもらった声だけ登録できます。確認欄にチェックしてください")
    ext = Path(filename).suffix.lower()
    if ext not in AUDIO_EXT:
        raise ValueError("音声ファイル(wav, m4a, mp3 など)を選んでください")
    if not data:
        raise ValueError("ファイルが空です")
    folder = paths.voices_dir() / safe_name(name)
    if folder.exists():
        shutil.rmtree(folder)  # 同じ名前は入れ直し(古い追加学習は別の声のものになるので消す)
    folder.mkdir(parents=True)
    (folder / f"ref{ext}").write_bytes(data)
    (folder / "consent.json").write_text(json.dumps({"consent": True}), encoding="utf-8")
    return {"name": folder.name, "lora": False}
