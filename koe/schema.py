"""大量生成の台本を読む。AI が返した文章に ``` や前置きが混じっていても取り出す。

形: {"items": [{"id": "001", "text": "読む文", "style": "ふつう"}]}
"""
import json
import re

from .styles import DEFAULT_STYLE, STYLES

MAX_ITEMS = 500
MAX_CHARS = 300


class ScriptError(ValueError):
    def __init__(self, errors: list[dict]):
        super().__init__("; ".join(f"{e['line']}件目: {e['message']}" for e in errors))
        self.errors = errors  # [{"line": 件目(0 は全体), "message": str}]


def _extract_json(source: str):
    source = source.strip().lstrip("﻿")
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", source):
        try:
            value, _ = decoder.raw_decode(source, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "items" in value:
            return value["items"]
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value
    raise ScriptError([{"line": 0, "message": "JSON が見つかりません。AI の返事をそのまま貼ってください"}])


def parse_script(source: str) -> list[dict]:
    rows = _extract_json(source)
    if not isinstance(rows, list) or not rows:
        raise ScriptError([{"line": 0, "message": "items が空です"}])
    if len(rows) > MAX_ITEMS:
        raise ScriptError([{"line": 0, "message": f"一度に作れるのは {MAX_ITEMS} 件までです"}])
    items, errors, seen = [], [], set()
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append({"line": n, "message": "{...} の形ではありません"})
            continue
        text = str(row.get("text") or "").strip()
        style = str(row.get("style") or DEFAULT_STYLE).strip()
        # id はファイル名になるので、使える文字だけにする
        item_id = re.sub(r"[^0-9A-Za-z_\-぀-ヿ一-鿿]", "", str(row.get("id") or ""))[:40]
        item_id = item_id or f"{n:03d}"
        if not text:
            errors.append({"line": n, "message": "text がありません"})
        elif len(text) > MAX_CHARS:
            errors.append({"line": n, "message": f"text が長すぎます({MAX_CHARS} 字まで)"})
        if style not in STYLES:
            errors.append({"line": n, "message": f"知らない型です: {style}"})
        if item_id.lower() in seen:
            errors.append({"line": n, "message": f"id が重なっています: {item_id}"})
        seen.add(item_id.lower())
        items.append({"id": item_id, "text": text, "style": style})
    if errors:
        raise ScriptError(errors)
    return items
