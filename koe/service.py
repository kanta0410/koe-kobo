"""画面(server.py)・MCP(mcp_server.py)・CLI(cli.py)が共通で使う入口。

作る順番は、この PC で1列、Colab で1列。Colab を借りて止めるのは、Colab の列のスレッドだけ。
"""
import atexit
import csv
import json
import os
import queue
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from . import __version__, pack, paths, settings, voices
from .engine import get_engine
from .prompt import build_prompt
from .schema import ScriptError, parse_script
from .styles import DEFAULT_STYLE, SAMPLES, STYLES, apply_style


class Service:
    def __init__(self, engine=None):
        self.engine = engine or get_engine()
        self.jobs: dict[str, dict] = {}
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._rate: float | None = None  # 1文字あたりの秒(実測の平均)
        self._closing = False
        self._idle_limit = float(os.environ.get("KOE_IDLE_SECONDS", "600"))  # 放置で切るまで
        self._colab_queue: queue.Queue = queue.Queue()
        self._session = None  # 借りている T4(ColabSession)
        self._keep = False  # 仕事が終わっても切らない(連続生成)
        self._idle_since: float | None = None
        self._disconnect = threading.Event()
        self._colab_message = ""
        self._colab_error = ""
        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()
        self._colab_worker = threading.Thread(target=self._work_colab_queue, daemon=True)
        self._colab_worker.start()
        atexit.register(self.close)
        if (paths.output_dir() / "colab_sessions").is_dir():
            threading.Thread(target=self._cleanup, daemon=True).start()

    @staticmethod
    def _cleanup() -> None:
        from .remote import cleanup_leftover
        try:
            cleanup_leftover()
        except Exception as e:
            print(f"前回の Colab を止められませんでした: {e}", file=sys.stderr)

    def close(self, timeout: float = 240) -> None:
        """終わるときに呼ぶ。Colab の仕事は中止して、借りた T4 が止まるまで待つ。"""
        self._closing = True
        busy = self.disconnect()
        deadline = time.time() + timeout
        while time.time() < deadline and self._colab_worker.is_alive() and (
                self._session or any(j["status"] in ("waiting", "running") for j in busy)):
            time.sleep(0.1)

    def disconnect(self) -> list[dict]:
        """切断ボタン。Colab の仕事を中止して、T4 を止める(止めるのは裏で行う)。"""
        with self._lock:
            busy = [j for j in self.jobs.values()
                    if j["status"] in ("waiting", "running") and j["device"] == "colab"]
            for job in busy:
                job["cancel"] = True
            self._disconnect.set()
        return busy

    def colab_status(self) -> dict:
        with self._lock:
            busy = any(j["device"] == "colab" and j["status"] in ("waiting", "running")
                       for j in self.jobs.values())
        session, since = self._session, self._idle_since
        left = None
        if session and self._keep and since and not busy:
            left = max(0, round(self._idle_limit - (time.time() - since)))
        return {"connected": bool(session), "busy": busy, "keep": bool(session) and self._keep,
                "message": self._colab_message, "error": self._colab_error, "idle_seconds_left": left}

    def make_samples(self, voice: str, device: str = "colab") -> str:
        """12の型の見本を、まとめて作る。"""
        folder = voices.voice_dir(voice)
        script = json.dumps({"items": [{"id": s, "text": SAMPLES[s], "style": s} for s in STYLES]},
                            ensure_ascii=False)
        return self.batch(script, voice, f"sample_{folder.name}", device)

    def state(self) -> dict:
        return {"version": __version__, "voices": voices.list_voices(),
                "styles": list(STYLES), "samples": SAMPLES, "engine": self.engine.status()}

    prompt = staticmethod(build_prompt)

    def add_voice(self, name: str, filename: str, data: bytes, consent: bool) -> dict:
        return voices.add_voice(name, filename, data, consent)

    def import_pack(self, data: bytes, consent: bool) -> dict:
        return pack.import_voice(data, consent)

    def export_pack(self, name: str) -> str:
        return str(pack.export_voice(name))

    def sample(self, voice: str, style: str) -> dict:
        """型の見本。作ってあれば url、なければ作り始めて job_id を返す(声を入れ直すと作り直す)。"""
        apply_style("", style)  # 知らない型はここでエラー
        folder = voices.voice_dir(voice)
        name, sub = f"{style}.wav", f"sample_{folder.name}"
        wav = paths.output_dir() / sub / name
        sources = [voices.ref_of(folder), folder / "lora" / "adapter_model.safetensors"]
        newest = max(p.stat().st_mtime for p in sources if p.is_file())
        with self._lock:
            pending = next((j["id"] for j in self.jobs.values() if j.get("dir") == sub
                            and j["status"] in ("waiting", "running")
                            and any(i["id"] == style and i["status"] in ("waiting", "running")
                                    for i in j["items"])), None)
        if pending:
            return {"url": None, "job_id": pending}
        if wav.is_file() and wav.stat().st_mtime >= newest:
            return {"url": f"/audio/{sub}/{name}", "job_id": None}
        script = json.dumps({"items": [{"id": style, "text": SAMPLES[style], "style": style}]}, ensure_ascii=False)
        return {"url": None, "job_id": self.batch(script, voice, sub)}

    def speak(self, text: str, voice: str, style: str = DEFAULT_STYLE,
              device: str = "local", keep: bool = False) -> str:
        script = json.dumps({"items": [{"id": "001", "text": text, "style": style}]}, ensure_ascii=False)
        return self.batch(script, voice, device=device, keep=keep)

    def batch(self, script: str, voice: str, sub: str | None = None, device: str = "local",
              keep: bool = False) -> str:
        """台本を検査して順番待ちに入れ、job_id を返す。だめなら ScriptError / ValueError。"""
        if device not in ("local", "colab"):
            raise ValueError("作る場所は local か colab です")
        items = parse_script(script)
        folder = voices.voice_dir(voice)
        job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        job = {"id": job_id, "dir": sub or job_id, "device": device, "stage": "順番待ち", "part": 0.0,
               "status": "waiting", "started": None, "finished": None, "cancel": False,
               "keep": bool(keep), "warm": False,
               "items": [{**it, "status": "waiting", "file": None, "error": None} for it in items]}
        with self._lock:
            self.jobs[job_id] = job
        (self._colab_queue if device == "colab" else self._queue).put((job_id, folder))
        return job_id

    def cancel(self, job_id: str) -> None:
        with self._lock:
            self._job(job_id)["cancel"] = True

    def _job(self, job_id: str) -> dict:
        if job_id not in self.jobs:
            raise KeyError(job_id)
        return self.jobs[job_id]

    def job(self, job_id: str) -> dict:
        with self._lock:
            job = self._job(job_id)
            items = [dict(it) for it in job["items"]]
            done = sum(it["status"] == "done" for it in items)
            failed = sum(it["status"] == "failed" for it in items)
            end = job["finished"] or time.time()
            elapsed = end - job["started"] if job["started"] else 0.0
            eta = None
            if job["status"] in ("waiting", "running"):
                if job["device"] == "colab":  # 準備に約5分(つないだあとは無し)、そのあと1件ずつ
                    setup = 0 if job["warm"] or done else max(0, 300 - elapsed)
                    eta = 8 * (len(items) - done - failed) + setup
                elif self._rate:
                    eta = self._rate * sum(len(it["text"]) for it in items
                                           if it["status"] in ("waiting", "running"))
            percent = 100 * (done + failed + job["part"]) / len(items)
            cold = job["device"] == "colab" and not job["warm"] and job["status"] == "running"
            if cold and not done + failed:
                percent = min(30.0, elapsed / 10)  # 準備の間は 30% までゆっくり進める
            elif cold:
                percent = 30 + 0.7 * percent
            if job["status"] == "done":
                percent = 100
            return {"id": job_id, "status": job["status"], "total": len(items), "done": done,
                    "failed": failed, "elapsed_seconds": round(elapsed, 1), "device": job["device"],
                    "stage": job["stage"], "percent": int(min(100, percent)), "dir": job["dir"],
                    "eta_seconds": None if eta is None else round(eta), "items": items,
                    "folder": str(paths.output_dir() / job["dir"])}

    def wait(self, job_id: str, timeout: float = 600) -> dict:
        deadline = time.time() + timeout
        while True:
            job = self.job(job_id)
            if job["status"] not in ("waiting", "running") or time.time() > deadline:
                return job
            time.sleep(0.2)

    def save(self, job_ids: list[str], dest: str = "") -> dict:
        """できた wav と一覧を、指定のフォルダの下の新しいフォルダにまとめて写す。"""
        dest = os.path.expandvars((dest or settings.load()["save_dir"]).strip().strip('"'))
        if not dest:
            raise ValueError("保存先のフォルダを入れてください")
        base = Path(dest).expanduser()
        if not base.is_absolute():
            raise ValueError("保存先は、ドライブ名から始まるフォルダの場所で入れてください")
        if not job_ids:
            raise ValueError("保存する音声がありません")
        jobs = [self.job(job_id) for job_id in dict.fromkeys(job_ids)]
        picked = []  # (元, 写したあとの名前, 件)
        for job in jobs:
            for it in job["items"]:
                source = Path(job["folder"]) / f"{it['id']}.wav"
                if it["status"] == "done" and source.is_file():
                    name = source.name if len(jobs) == 1 else f"{job['id']}_{source.name}"
                    picked.append((source, name, it))
        if not picked:
            raise ValueError("保存できる音声がまだありません")
        stem = f"koe_{jobs[0]['id'] if len(jobs) == 1 else time.strftime('%Y%m%d-%H%M%S')}"
        folder, n = base / stem, 1
        try:
            base.mkdir(parents=True, exist_ok=True)
            while folder.exists():  # 前に保存したものは上書きしない
                n += 1
                folder = base / f"{stem}_{n}"
            folder.mkdir()
            for source, name, _ in picked:
                shutil.copy2(source, folder / name)
        except OSError as e:
            raise ValueError(f"保存できませんでした: {e}") from e
        self._index([{**it, "file": name} for _, name, it in picked], folder)
        return {"folder": str(folder), "count": len(picked)}

    def _begin(self, job_id: str):
        job = self.jobs[job_id]
        job["started"], job["status"] = time.time(), "running"
        return job, paths.output_dir() / job["dir"]

    def _finish(self, job_id: str, job: dict, out_dir) -> None:
        for item in job["items"]:
            if item["status"] in ("waiting", "running"):
                item["status"] = "cancelled" if job["cancel"] else "failed"
                item["error"] = item["error"] or (None if job["cancel"] else job["stage"])
        job["finished"], job["part"] = time.time(), 0.0
        self._index(job["items"], out_dir)
        job["status"] = "cancelled" if job["cancel"] else "done"
        self._save(job_id, out_dir)

    def _work(self) -> None:
        while True:
            job_id, folder = self._queue.get()
            job, out_dir = self._begin(job_id)
            self._work_local(job_id, job, folder, out_dir)
            self._finish(job_id, job, out_dir)

    def _work_local(self, job_id, job, folder, out_dir) -> None:
        for item in job["items"]:
            if job["cancel"]:
                break
            item["status"], job["part"] = "running", 0.0
            job["stage"] = "作っています(1本目はモデルの読み込みで1〜2分)"
            t0, name = time.time(), f"{item['id']}.wav"

            def progress(fraction, job=job):
                job["part"], job["stage"] = min(0.95, fraction), "作っています"

            try:
                self.engine.synthesize(item["text"], item["style"], folder, out_dir / name, progress)
                item["file"], item["status"] = name, "done"
                rate = (time.time() - t0) / max(1, len(item["text"]))
                self._rate = rate if self._rate is None else 0.7 * self._rate + 0.3 * rate
            except Exception as e:  # 1件の失敗で全体を止めない
                item["error"], item["status"] = f"{type(e).__name__}: {e}"[:300], "failed"
            job["part"] = 0.0
            self._save(job_id, out_dir)

    def _work_colab_queue(self) -> None:
        tick = min(1.0, self._idle_limit / 4)
        while True:
            try:
                job_id, folder = self._colab_queue.get(timeout=tick)
            except queue.Empty:
                expired = bool(self._idle_since) and time.time() - self._idle_since >= self._idle_limit
                if self._disconnect.is_set() or expired:
                    self._drop_session("放置したので自動で切りました" if expired else "")
                    self._disconnect.clear()
                continue
            job, out_dir = self._begin(job_id)
            if not (job["cancel"] or self._closing):
                self._work_colab(job_id, job, folder, out_dir)
            job["cancel"] = job["cancel"] or self._closing
            # つないだままにしないときは、次の仕事が無ければここで止める(止まってから「完了」にする)
            if self._session and (self._disconnect.is_set() or self._closing
                                  or (not self._keep and self._colab_queue.empty())):
                self._drop_session("", job)
            self._disconnect.clear()
            self._idle_since = time.time() if self._session else None
            self._finish(job_id, job, out_dir)

    def _drop_session(self, reason: str, job: dict | None = None) -> None:
        session, self._idle_since = self._session, None
        if session is None:
            return

        def stage(message):
            self._colab_message = message
            if job:
                job["stage"] = message

        try:
            session.close(stage)
            self._colab_message, self._colab_error = reason, ""
        except Exception as e:
            self._colab_message, self._colab_error = "", str(e)[-900:]
            if job:
                job["stage"] = self._colab_error
            print(f"Colab: {e}", file=sys.stderr)
        self._session, self._keep = None, False

    def _work_colab(self, job_id, job, folder, out_dir) -> None:
        from .remote import ColabSession

        by_id = {it["id"]: it for it in job["items"]}
        self._idle_since, self._colab_error = None, ""
        self._keep = self._keep or job["keep"]

        def on_item(item_id, error):
            item = by_id[item_id]
            if error:
                item["error"], item["status"] = error, "failed"
            else:
                item["file"], item["status"] = f"{item_id}.wav", "done"
            self._save(job_id, out_dir)

        def on_stage(message):
            job["stage"] = self._colab_message = message

        def cancelled():
            return job["cancel"] or self._closing

        # つないだままの T4 が Colab 側で切れていたら、借り直して1回だけやり直す
        for _ in range(2):
            reused = self._session is not None
            job["warm"] = reused
            try:
                if not reused:
                    self._session = ColabSession()
                    if not self._session.open(on_stage, cancelled):
                        self._keep = False
                        return
                left = [it for it in job["items"] if it["status"] == "waiting"]
                self._session.generate(left, folder, out_dir, on_item=on_item,
                                       on_stage=on_stage, cancelled=cancelled)
                self._colab_message = "つながっています"
                return
            except Exception as e:
                keep = self._keep
                message = f"{e}"[-900:]
                print(f"Colab: {e}", file=sys.stderr)
                self._drop_session("")
                self._colab_error = self._colab_error or message
                job["stage"] = self._colab_error
                if not reused or cancelled():
                    return
                self._keep = keep

    @staticmethod
    def _index(items, out_dir) -> None:
        """納品用の一覧(どのファイルが何を読んでいるか)。"""
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with (out_dir / "index.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["file", "style", "text", "status"])
                for it in items:
                    text = it["text"]
                    if text.startswith(("=", "+", "-", "@")):  # 表計算ソフトで式として動かないように
                        text = "'" + text
                    writer.writerow([it["file"] or "", it["style"], text, it["status"]])
        except OSError as e:
            print(f"index.csv を書けませんでした: {e}", file=sys.stderr)

    def _save(self, job_id: str, out_dir) -> None:
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "manifest.json").write_text(
                json.dumps(self.job(job_id), ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:  # 記録が書けなくても、順番待ちは止めない
            print(f"manifest を書けませんでした: {e}", file=sys.stderr)


__all__ = ["Service", "ScriptError"]
