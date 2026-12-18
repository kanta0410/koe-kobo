"""画面のためのローカルサーバー。127.0.0.1 だけで待つ。約束は docs/CONTRACT.md。

python -m koe.server [--port N]
"""
import argparse
import base64
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import paths, settings
from .schema import ScriptError
from .service import Service
from .styles import DEFAULT_STYLE

UI = Path(__file__).resolve().parent / "ui" / "index.html"
THEMES = UI.with_name("themes.css")
MAX_BODY = 100 * 1024 * 1024  # 声のファイル(base64)が入る大きさ
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; media-src 'self'; img-src data:; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")


class NotFound(Exception):
    pass


def _text(body: dict, key: str, default: str | None = None) -> str:
    value = body.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"{key} がありません")
    return value


def page() -> bytes:
    """画面。見た目の指定と themes.css を差し込む。"""
    html = UI.read_text(encoding="utf-8")
    html = html.replace('data-design="classic"', f'data-design="{settings.load()["design"]}"', 1)
    return html.replace("/*THEMES*/", THEMES.read_text(encoding="utf-8"), 1).encode("utf-8")


def _flag(body: dict, key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} は true か false です")
    return value


def _range(header: str | None, size: int) -> tuple[int, int] | None:
    """Range: bytes=a-b を (始め, 終わり) にする。使えない指定は無視して全部返す。"""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not match or match.group(1) == match.group(2) == "":
        return None
    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(0, size - int(last)), size - 1
    return (start, end) if start <= end else None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows では True だと、同じポートを2つのサーバーが取れてしまう
    allow_reuse_address = False

    def __init__(self, port: int, service: Service):
        super().__init__(("127.0.0.1", port), Handler)
        self.service = service

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/"


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "koe"
    sys_version = ""
    timeout = 60

    def log_message(self, format, *args):  # 文章をログに残さない。pythonw では stderr も無い
        pass

    # --- 返す ---
    def _send(self, status: int, data: bytes, content_type: str, headers: dict | None = None):
        self.send_response(status)
        for key, value in {"Content-Type": content_type, "Content-Length": str(len(data)),
                           "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                           **(headers or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, value, status: int = 200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self._send(status, data, "application/json; charset=utf-8")

    def _error(self, status: int, message: str, errors: list | None = None):
        self._json({"error": message, "errors": errors or []}, status)

    # --- 受ける ---
    def _host_ok(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _run(self, handle):
        try:
            handle()
        except ConnectionError:
            pass  # 相手が先に閉じた(再生の途中など)
        except ScriptError as e:
            self._error(400, str(e), e.errors)
        except ValueError as e:
            self._error(400, str(e))
        except NotFound:
            self._error(404, "見つかりません")
        except Exception as e:
            self._error(500, f"{type(e).__name__}: {e}"[:300])

    def do_GET(self):
        if not self._host_ok():
            return self._error(403, "この宛先からは使えません")
        self._run(self._get)

    def do_POST(self):
        # 断るときも本文は読み切る(読まずに閉じると、相手に返事が届かないことがある)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self._error(400, "Content-Length が不正です")
        if length > MAX_BODY:
            return self._error(413, "ファイルが大きすぎます")
        raw = self.rfile.read(length)
        if not self._host_ok():
            return self._error(403, "この宛先からは使えません")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            return self._error(403, "ほかのサイトからは使えません")
        if self.headers.get_content_type() != "application/json" or "Content-Type" not in self.headers:
            return self._error(415, "Content-Type は application/json にしてください")
        self._run(lambda: self._post(raw))

    def _job(self, job_id: str) -> dict:
        try:
            return self.server.service.job(job_id)
        except KeyError:
            raise NotFound from None

    def _get(self):
        url = urlsplit(self.path)
        service = self.server.service
        parts = url.path.split("/")[1:]
        if url.path == "/":
            self._send(200, page(), "text/html; charset=utf-8",
                       {"Content-Security-Policy": CSP})
        elif url.path == "/api/state":
            self._json(service.state())
        elif url.path == "/api/colab":
            self._json(service.colab_status())
        elif url.path == "/api/settings":
            self._json({**settings.load(), "designs": settings.DESIGNS})
        elif url.path == "/api/prompt":
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            self._json({"prompt": service.prompt(query.get("topic", ""), int(query.get("count", 10)),
                                                 query.get("style", ""))})
        elif len(parts) == 3 and parts[:2] == ["api", "jobs"]:
            self._json(self._job(unquote(parts[2])))
        elif len(parts) == 3 and parts[0] == "audio":
            self._audio(unquote(parts[1]), unquote(parts[2]))
        else:
            raise NotFound

    def _audio(self, job_id: str, name: str):
        for part in (job_id, name):
            if not part or part.startswith(".") or any(c in part for c in '\\/:\0'):
                raise NotFound
        root = paths.output_dir().resolve()
        target = (root / job_id / name).resolve()
        if not (target.is_relative_to(root) and target.suffix == ".wav" and target.is_file()):
            raise NotFound
        data = target.read_bytes()
        span = _range(self.headers.get("Range"), len(data))
        headers = {"Accept-Ranges": "bytes"}
        if span:
            headers["Content-Range"] = f"bytes {span[0]}-{span[1]}/{len(data)}"
            data = data[span[0]:span[1] + 1]
        self._send(206 if span else 200, data, "audio/wav", headers)

    def _post(self, raw: bytes):
        body = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(body, dict):
            raise ValueError("JSON の形が違います")
        service = self.server.service
        parts = urlsplit(self.path).path.split("/")[1:]
        if parts == ["api", "samples"]:
            self._json({"job_id": service.make_samples(_text(body, "voice"), _text(body, "device", "colab"))})
        elif parts == ["api", "sample"]:
            self._json(service.sample(_text(body, "voice"), _text(body, "style")))
        elif parts == ["api", "speak"]:
            job_id = service.speak(_text(body, "text"), _text(body, "voice"),
                                   _text(body, "style", DEFAULT_STYLE),
                                   device=_text(body, "device", "local"), keep=_flag(body, "keep"))
            self._json({"job_id": job_id})
        elif parts == ["api", "batch"]:
            job_id = service.batch(_text(body, "script"), _text(body, "voice"),
                                   device=_text(body, "device", "local"), keep=_flag(body, "keep"))
            self._json({"job_id": job_id})
        elif len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
            job_id = unquote(parts[2])
            self._job(job_id)
            service.cancel(job_id)
            self._json({})
        elif parts == ["api", "colab", "disconnect"]:
            service.disconnect()
            self._json({})
        elif parts == ["api", "settings"]:
            self._json({**settings.save(body), "designs": settings.DESIGNS})
        elif parts == ["api", "save"]:
            job_ids = body.get("job_ids")
            if not isinstance(job_ids, list) or not all(isinstance(i, str) for i in job_ids):
                raise ValueError("job_ids がありません")
            try:
                self._json(service.save(job_ids, _text(body, "dest", "")))
            except KeyError:
                raise NotFound from None
        elif parts == ["api", "open"]:
            folder = Path(self._job(_text(body, "job_id"))["folder"])
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
            self._json({})
        elif parts == ["api", "packs"]:
            data = base64.b64decode(_text(body, "data_base64"), validate=True)
            self._json(service.import_pack(data, body.get("consent")))
        elif parts == ["api", "export"]:
            path = service.export_pack(_text(body, "name"))
            os.startfile(Path(path).parent)
            self._json({"path": path})
        elif parts == ["api", "voices"]:
            data = base64.b64decode(_text(body, "data_base64"), validate=True)
            self._json(service.add_voice(_text(body, "name"), _text(body, "filename"),
                                         data, body.get("consent")))
        else:
            raise NotFound


def serve(port: int = 0, service: Service | None = None) -> Server:
    """裏で待ち受けを始めて、サーバーを返す。止めるときは shutdown() と server_close()。"""
    server = Server(port, service or Service())
    server.thread = threading.Thread(target=server.serve_forever, daemon=True)
    server.thread.start()
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="こえ工房のローカルサーバー")
    parser.add_argument("--port", type=int, default=0)
    server = serve(parser.parse_args(argv).port)
    print(server.url, flush=True)
    try:
        while server.thread.is_alive():
            server.thread.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
