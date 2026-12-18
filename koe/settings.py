"""設定。既定は config.json(納品する人が直す1か所)、画面で変えた値は settings.json(使う人の分)。"""
import json
import sys

from . import paths

DESIGNS = {"classic": "昔ながら", "modern": "すっきり", "dark": "夜", "large": "大きな文字"}
DEFAULTS = {"design": "classic", "save_dir": "", "keep_connected": False}


def _read(path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:  # 書き間違いがあっても、アプリは開く
        print(f"{path.name} を読めませんでした: {e}", file=sys.stderr)
        return {}
    return value if isinstance(value, dict) else {}


def _valid(key: str, value) -> bool:
    if key == "design":
        return value in DESIGNS
    return isinstance(value, type(DEFAULTS[key]))


def load() -> dict:
    result = dict(DEFAULTS)
    for source in (_read(paths.APP / "config.json"), _read(paths.home() / "settings.json")):
        result.update({k: v for k, v in source.items() if k in DEFAULTS and _valid(k, v)})
    return result


def save(changes: dict) -> dict:
    for key, value in changes.items():
        if key not in DEFAULTS or not _valid(key, value):
            raise ValueError(f"設定が違います: {key}")
    path = paths.home() / "settings.json"
    mine = {**_read(path), **changes}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mine, ensure_ascii=False, indent=1), encoding="utf-8")
    return load()
