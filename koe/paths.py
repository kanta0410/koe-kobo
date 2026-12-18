"""置き場所。KOE_HOME を指定すると、重み・声・出力をまるごと別のドライブに置ける。"""
import os
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


def home() -> Path:
    return Path(os.environ.get("KOE_HOME") or APP)


def voices_dir() -> Path:
    return home() / "voices"


def output_dir() -> Path:
    return home() / "output"


def model_dir() -> Path:
    return home() / "models" / "irodori"


# codec などの取得先もアプリの中にまとめる(オフラインで動き、フォルダを消せば全部消える)
os.environ.setdefault("HF_HOME", str(home() / "models" / "hf"))
