"""AI エージェント向けの入口。`python -m koe.mcp_server` で動く stdio の MCP サーバー。

標準ライブラリだけで JSON-RPC 2.0 を1行1メッセージでやり取りする。
MCP の2つの世代の両方に答える(https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning):
  - 新しい形(2026-07-28): 握手なし。要求ごとに _meta で版を伝える。server/discover がある
  - 以前の形(2025-11-25 まで): initialize で版を決める
stdout はプロトコル専用。ほかの出力(エンジンの print など)はすべて stderr に回す。
"""
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, paths, voices
from .schema import MAX_CHARS, MAX_ITEMS, ScriptError
from .service import Service
from .styles import DEFAULT_STYLE, STYLES

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2024-11-05")  # 先頭が既定
META = "io.modelcontextprotocol/"
SERVER_INFO = {"name": "koe-koubou", "version": __version__}
INSTRUCTIONS = (
    "こえ工房: 登録した声で日本語を読み上げ、wav を作る。本人の許可がある声だけを使う。"
    "CPU では時間がかかるので、speak と batch_generate が返す job_id を job_status で確かめる。"
)
MAX_WAIT = 30.0  # 待つ間は次の要求を読まないので、短くしておく
MAX_AUDIO_BYTES = 200 * 1024 * 1024

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = (
    -32700, -32600, -32601, -32602, -32603)
UNSUPPORTED_VERSION = -32022


class RpcError(Exception):
    def __init__(self, code: int, message: str, data=None):
        super().__init__(message)
        self.code, self.data = code, data


def _schema(properties: dict, required: tuple = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


_VOICE = {"type": "string", "description": "登録した声の名前(list_voices_and_styles で確認)"}
_STYLE = {"type": "string", "enum": list(STYLES), "description": f"読み方の型。省くと「{DEFAULT_STYLE}」"}
_JOB_ID = {"type": "string", "description": "speak / batch_generate が返した job_id"}
_DEVICE = {"type": "string", "enum": ["local", "colab"],
           "description": "colab は利用者の Google アカウントの T4 で作る(速い。声と台本が Colab に"
                          "上がるので、利用者の同意が必要)。省くと local"}
_KEEP = {"type": "boolean",
         "description": "colab の連続生成。true なら T4 をつないだままにして、次を速く作る。"
                        "10分使わないと自動で止まる。終わったら colab_disconnect を呼ぶ"}


def _wait(default: int) -> dict:
    return {"type": "number", "minimum": 0, "maximum": MAX_WAIT,
            "description": f"完成を待つ秒数(0 ですぐ返す。省くと {default})"}


TOOLS = [
    {"name": "list_voices_and_styles",
     "description": "登録済みの声、使える型、エンジンの状態を返す。",
     "inputSchema": _schema({})},
    {"name": "speak",
     "description": f"1つの文({MAX_CHARS} 字まで)を読み上げて wav を作る。少しだけ待ち、"
                    "終わらなければ job_id を返すので job_status で確かめる。",
     "inputSchema": _schema({"text": {"type": "string"}, "voice": _VOICE, "style": _STYLE,
                             "device": _DEVICE, "keep_connected": _KEEP,
                             "wait_seconds": _wait(10)}, ("text", "voice"))},
    {"name": "batch_generate",
     "description": f"台本の JSON から最大 {MAX_ITEMS} 件をまとめて作る。待たずに job_id を返す。"
                    '形: {"items":[{"id":"001","text":"読む文","style":"ふつう"}]}',
     "inputSchema": _schema({"script": {"type": ["string", "object"],
                                        "description": "台本(JSON の文字列かオブジェクト)"},
                             "voice": _VOICE, "device": _DEVICE, "keep_connected": _KEEP},
                            ("script", "voice"))},
    {"name": "job_status",
     "description": "作成の進み具合と、できた wav の場所を返す。",
     "inputSchema": _schema({"job_id": _JOB_ID, "wait_seconds": _wait(0)}, ("job_id",))},
    {"name": "cancel_job",
     "description": "残りの作成を取り消す。作っている途中の1件は最後まで作る。",
     "inputSchema": _schema({"job_id": _JOB_ID}, ("job_id",))},
    {"name": "colab_disconnect",
     "description": "連続生成で借りている Colab の T4 を止める。作っている途中の colab の仕事は中止する。",
     "inputSchema": _schema({})},
    {"name": "script_prompt",
     "description": "batch_generate に渡す台本を書くための指示文を返す。",
     "inputSchema": _schema({"topic": {"type": "string"},
                             "count": {"type": "integer", "minimum": 1, "maximum": 200},
                             "style": _STYLE})},
    {"name": "add_voice",
     "description": "このパソコンの音声ファイルを声として登録する。consent=true は、声の本人が"
                    "使うことを許可したと利用者が明言したときだけ指定する。",
     "inputSchema": _schema({
         "name": {"type": "string", "description": "声の名前"},
         "path": {"type": "string", "description": "音声ファイルの絶対パス(wav, m4a, mp3 など)"},
         "consent": {"type": "boolean", "description": "本人の声か、本人の許可がある"},
         "overwrite": {"type": "boolean",
                       "description": "同じ名前を入れ直す(追加学習の結果も消える)"},
     }, ("name", "path", "consent"))},
]


def _text_arg(args: dict, key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} を文字列で指定してください")
    return value


def _keep_arg(args: dict) -> bool:
    value = args.get("keep_connected", False)
    if not isinstance(value, bool):
        raise ValueError("keep_connected は true か false で指定してください")
    return value


def _wait_arg(args: dict, default: float) -> float:
    value = args.get("wait_seconds", default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("wait_seconds は数で指定してください")
    return max(0.0, min(float(value), MAX_WAIT))


class Tools:
    def __init__(self):
        self._service: Service | None = None

    @property
    def service(self) -> Service:
        if self._service is None:  # initialize と tools/list はエンジンなしで答える
            self._service = Service()
        return self._service

    def _summary(self, job: dict) -> dict:
        folder = Path(job["folder"])
        for item in job["items"]:
            if item.get("file"):
                item["path"] = str(folder / item["file"])
        return {"job_id": job["id"], **{k: v for k, v in job.items() if k != "id"}}

    def _job(self, job_id: str, wait: float = 0.0) -> dict:
        if job_id in self.service.jobs:
            return self._summary(self.service.wait(job_id, wait) if wait else self.service.job(job_id))
        # サーバーを立ち上げ直したあとは、出力フォルダの記録を読む
        if re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", job_id):
            manifest = paths.output_dir() / job_id / "manifest.json"
            if manifest.is_file():
                job = json.loads(manifest.read_text(encoding="utf-8"))
                if job["status"] in ("waiting", "running"):
                    job["status"] = "interrupted"  # このサーバーでは続きを作らない
                return self._summary(job)
        raise ValueError(f"job が見つかりません: {job_id}")

    def list_voices_and_styles(self, args: dict) -> dict:
        state = self.service.state()
        return {"voices": state["voices"], "styles": state["styles"], "engine": state["engine"],
                "colab": self.service.colab_status()}

    def speak(self, args: dict) -> dict:
        wait = _wait_arg(args, 10)
        job_id = self.service.speak(_text_arg(args, "text"), _text_arg(args, "voice"),
                                    args.get("style") or DEFAULT_STYLE,
                                    device=str(args.get("device") or "local"), keep=_keep_arg(args))
        return self._job(job_id, wait)

    def batch_generate(self, args: dict) -> dict:
        script = args.get("script")
        if isinstance(script, (dict, list)):
            script = json.dumps(script, ensure_ascii=False)
        if not isinstance(script, str):
            raise ValueError("script に台本の JSON を指定してください")
        job_id = self.service.batch(script, _text_arg(args, "voice"), device=str(args.get("device") or "local"),
                                    keep=_keep_arg(args))
        job = self.service.job(job_id)
        return {"job_id": job_id, "status": job["status"], "total": job["total"],
                "folder": job["folder"], "eta_seconds": job["eta_seconds"]}

    def job_status(self, args: dict) -> dict:
        return self._job(_text_arg(args, "job_id"), _wait_arg(args, 0))

    def cancel_job(self, args: dict) -> dict:
        job_id = _text_arg(args, "job_id")
        if job_id not in self.service.jobs:
            raise ValueError(f"このサーバーで作っている job ではありません: {job_id}")
        self.service.cancel(job_id)
        return self._job(job_id)

    def colab_disconnect(self, args: dict) -> dict:
        self.service.disconnect()
        return self.service.colab_status()

    def script_prompt(self, args: dict) -> str:
        return self.service.prompt(str(args.get("topic") or ""), args.get("count", 10),
                                   str(args.get("style") or ""))

    def add_voice(self, args: dict) -> dict:
        if args.get("consent") is not True:
            raise ValueError("声の本人の許可が必要です。利用者に確かめてから consent=true にしてください")
        name = voices.safe_name(_text_arg(args, "name"))
        source = Path(_text_arg(args, "path"))
        if not source.is_absolute():
            raise ValueError("path は絶対パスで指定してください")
        if source.suffix.lower() not in voices.AUDIO_EXT:  # 音声以外は読まない
            raise ValueError("音声ファイル(wav, m4a, mp3 など)を指定してください")
        if not source.is_file():
            raise ValueError(f"ファイルがありません: {source}")
        if source.stat().st_size > MAX_AUDIO_BYTES:
            raise ValueError("ファイルが大きすぎます(200MB まで)")
        folder = paths.voices_dir() / name
        if folder.exists():
            if args.get("overwrite") is not True:
                raise ValueError(f"同じ名前の声があります: {name}。入れ直すときは、利用者に確かめて"
                                 " overwrite=true にしてください(追加学習の結果も消えます)")
            if source.resolve().is_relative_to(folder.resolve()):
                raise ValueError("入れ直す声のフォルダの中のファイルは指定できません")
        return self.service.add_voice(name, source.name, source.read_bytes(), True)

    def call(self, name: str, args: dict) -> dict:
        if name not in {t["name"] for t in TOOLS}:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}")
        try:
            value = getattr(self, name)(args)
        except ScriptError as e:
            return _tool_result({"error": str(e), "errors": e.errors}, is_error=True)
        except Exception as e:  # 道具の失敗は、AI が直せるように結果として返す
            message = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
            return _tool_result({"error": message}, is_error=True)
        return _tool_result(value)


def _tool_result(value, is_error: bool = False) -> dict:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def dispatch(tools: Tools, method: str, params: dict) -> dict:
    meta = params.get("_meta")
    version = meta.get(META + "protocolVersion") if isinstance(meta, dict) else None
    modern = version is not None or method == "server/discover"
    if modern and method != "initialize":
        if version is None or not isinstance(meta.get(META + "clientCapabilities"), dict):
            raise RpcError(INVALID_PARAMS, "_meta に protocolVersion と clientCapabilities が必要です")
        if version not in MODERN_VERSIONS:
            raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version",
                           {"supported": [*MODERN_VERSIONS, *LEGACY_VERSIONS], "requested": version})

    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS}

    cache = {"ttlMs": 3_600_000, "cacheScope": "private"}
    if method == "ping":
        result = {}
    elif method == "server/discover":
        result = {"supportedVersions": list(MODERN_VERSIONS), "capabilities": {"tools": {}},
                  "instructions": INSTRUCTIONS, **cache}
    elif method == "tools/list":
        result = {"tools": TOOLS, **(cache if modern else {})}
    elif method == "tools/call":
        args = params.get("arguments", {})
        if not isinstance(params.get("name"), str) or not isinstance(args, dict):
            raise RpcError(INVALID_PARAMS, "name と arguments の形が違います")
        result = tools.call(params["name"], args)
    else:
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")
    if modern:
        result = {"resultType": "complete", **result, "_meta": {META + "serverInfo": SERVER_INFO}}
    return result


def handle_line(tools: Tools, line: bytes) -> dict | None:
    """1行を処理して、返すメッセージ(返さないときは None)。"""
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": PARSE_ERROR, "message": "Parse error"}}
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": INVALID_REQUEST, "message": "Invalid Request"}}
    if "id" not in message or "method" not in message:
        return None  # 通知と、こちらから出していない要求への返事は無視する
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    try:
        params = message.get("params", {})
        if not isinstance(message["method"], str) or not isinstance(params, dict):
            raise RpcError(INVALID_REQUEST, "Invalid Request")
        reply["result"] = dispatch(tools, message["method"], params)
    except RpcError as e:
        reply["error"] = {"code": e.code, "message": str(e),
                          **({"data": e.data} if e.data is not None else {})}
    except Exception as e:
        print(f"koe.mcp_server: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        reply["error"] = {"code": INTERNAL_ERROR, "message": "Internal error"}
    return reply


def _claim_stdout():
    """本物の stdout を確保し、以後の print や C 拡張の出力は stderr へ送る。"""
    sys.stdout.flush()
    protocol = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stdout = sys.stderr
    return protocol


def main() -> None:
    out = _claim_stdout()
    tools = Tools()
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        reply = handle_line(tools, line)
        if reply is not None:
            out.write(json.dumps(reply).encode("ascii") + b"\n")
            out.flush()


if __name__ == "__main__":
    main()
