"""利用者自身の Colab(T4)で作る。

借りる → 声を上げる → VM の裏でモデルを読み込んで待つ → 台本を渡す → できた順に取る → 止める(必ず)。
つないだまま台本を何度も渡せる(連続生成)。止める係は3つ:
  1. ColabSession.close()  … 仕事の終わり・10分の放置・切断ボタン・アプリの終了
  2. koe.watchdog          … アプリが異常終了したとき(別のプロセスが見張る)
  3. cleanup_leftover()    … それでも残ったら、次の起動で
借りたセッション名は手元に書く。止めるのは、記録にある自分のセッションだけ。
"""
import ctypes
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from . import paths, voices
from .styles import apply_style
from .train import Colab, TrainError, endpoints, find_colab, remote_python, stop_session

WORKER = Path(__file__).with_name("remote_worker.py")
REMOTE = "/content/koe"
PART_BYTES = 8 * 1024 * 1024  # 大きいと upload が時間切れになる

LAUNCH = """\
import subprocess, sys
p = subprocess.Popen([sys.executable, "/content/koe/remote_worker.py"],
                     stdout=open("/content/koe/run.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
open("/content/koe/pid", "w").write(str(p.pid))
"""

# VM の中で、台本を置いて(初回)、進みがあるか WAIT 秒待ってから様子を返す
POLL = """\
import json, os, time
def read(path):
    try:
        return open(path, errors="replace").read()
    except OSError:
        return ""
def alive():
    stat = read("/proc/" + (read("/content/koe/pid") or "none") + "/stat")
    return bool(stat) and stat.rsplit(")", 1)[-1].split()[0] != "Z"
job = "/content/koe/jobs/" + JOB
if PAYLOAD and not os.path.exists(job + "/job.json"):
    os.makedirs(job, exist_ok=True)
    with open(job + "/job.tmp", "w") as f:
        f.write(PAYLOAD)
    os.replace(job + "/job.tmp", job + "/job.json")
end = time.time() + WAIT
while True:
    state = json.loads(read(job + "/status.json") or "{}")
    worker = json.loads(read("/content/koe/status.json") or "{}")
    count = len(state.get("files", [])) + len(state.get("failed", {}))
    running = alive()
    if state.get("done") or count > SEEN or worker.get("done") or not running or time.time() >= end:
        break
    time.sleep(0.3)
out = {"job": state, "worker": worker, "alive": running}
if not running or worker.get("done"):
    out["log"] = read("/content/koe/run.log")[-2000:]
print("KOE_STATUS " + json.dumps(out))
"""


def _records() -> Path:
    """借りているセッションの記録。1件1ファイル(名前はセッション名、中身は「プロセス番号、endpoint」)。"""
    return paths.output_dir() / "colab_sessions"


def _read_record(record: Path) -> tuple[str, str | None]:
    lines = record.read_text(encoding="utf-8").split()
    return (lines[0] if lines else ""), (lines[1] if len(lines) > 1 else None)


def _alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    # Windows の os.kill(pid, 0) は相手を終わらせてしまうので使わない
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
    kernel.CloseHandle(ctypes.c_void_p(handle))
    return code.value == 259  # STILL_ACTIVE


def cleanup_leftover() -> None:
    """止める前に落ちたアプリのセッションだけを止める。動いているアプリのものには触らない。"""
    if not _records().is_dir():
        return
    for record in _records().glob("koe-*"):
        try:
            owner, endpoint = _read_record(record)
        except OSError:  # 見張りがちょうど片付けた
            continue
        if owner.isdigit() and _alive(int(owner)):
            continue
        if stop_session(Colab(find_colab()), record.name, endpoint, 5.0):
            record.unlink(missing_ok=True)


_watchdogs: list = []  # 動いたままの見張り(手放すと「まだ動いている」の警告が出る)


def _start_watchdog(session: str) -> None:
    """アプリが落ちても止められるように、切り離した別のプロセスで見張る。"""
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if os.name == "nt" and windowless.is_file():
        python = windowless
    command = [str(python), "-m", "koe.watchdog", str(os.getpid()), session]
    options = {"cwd": paths.APP, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "env": {**os.environ, "PYTHONPATH": str(paths.APP)}}
    if os.name != "nt":
        _watchdogs.append(subprocess.Popen(command, start_new_session=True, **options))
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:  # 親がまとめて終わらせる仕組み(job)から外れる
        _watchdogs.append(subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                                           **options))
    except OSError:  # 外れることを許さない親もある
        _watchdogs.append(subprocess.Popen(command, creationflags=flags, **options))


class ColabSession:
    """借りた T4 を1つ持つ。呼ぶのは1つのスレッドだけ。"""

    def __init__(self, pause: float | None = None, max_minutes: float = 90.0):
        self.pause = float(os.environ.get("KOE_COLAB_PAUSE", "8")) if pause is None else pause
        self.max_minutes = max_minutes
        self.colab = Colab(find_colab())
        self.name = f"koe-tts-{dt.datetime.now():%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        self.endpoint: str | None = None
        self.ready = False
        self._voices: dict[tuple, str] = {}
        self._jobs = 0
        self._work: Path | None = None
        self._record = _records() / self.name

    def open(self, on_stage, cancelled) -> bool:
        """借りて、作る側を動かす。途中で中止されたら False(呼んだ側が close する)。"""
        paths.output_dir().mkdir(parents=True, exist_ok=True)
        self._work = Path(tempfile.mkdtemp(prefix=".colab-", dir=paths.output_dir()))
        on_stage("Colab につないでいます")
        self.colab("sessions", timeout=300)  # ログインできていなければ、借りる前にここで分かる
        if cancelled():
            return False
        self._record.parent.mkdir(parents=True, exist_ok=True)
        self._record.write_text(str(os.getpid()), encoding="utf-8")
        _start_watchdog(self.name)
        on_stage("T4 を借りています")
        self.colab("new", "-s", self.name, "--gpu", "T4")
        listed = self.colab("sessions", check=False, timeout=300).stdout
        self.endpoint = next((e for e, n in endpoints(listed).items() if n == self.name), None)
        if self.endpoint:
            self._record.write_text(f"{os.getpid()}\n{self.endpoint}", encoding="utf-8")
        self._python(f"import os; os.makedirs({REMOTE + '/jobs'!r}, exist_ok=True)\n")
        if cancelled():
            return False
        self._upload(WORKER, "remote_worker.py")
        self._python(LAUNCH)
        self.ready = True
        return True

    def _python(self, code: str, check=True):
        return remote_python(self.colab, self.name, self._work, code, check=check)

    def _upload(self, local: Path, remote: str) -> None:
        for attempt in range(3):
            try:
                self.colab("upload", "-s", self.name, str(local), f"{REMOTE}/{remote}")
                return
            except TrainError:
                if attempt == 2:
                    raise

    def _voice(self, folder: Path, on_stage, cancelled) -> str | None:
        """声を1回だけ上げて、VM の中の番号を返す。入れ直された声は上げ直す。"""
        source = voices.ref_of(folder)
        files = [source]
        if voices.has_lora(folder):
            files += [folder / "lora" / "adapter_config.json", folder / "lora" / "adapter_model.safetensors"]
        key = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
        if key in self._voices:
            return self._voices[key]
        number = str(len(self._voices))
        base = f"voices/{number}"
        uploads = [(source, f"source{source.suffix.lower()}")]
        parts = []
        if len(files) > 1:
            uploads.append((files[1], "lora/adapter_config.json"))
            with files[2].open("rb") as f:
                k = 0
                while chunk := f.read(PART_BYTES):
                    part = self._work / f"lora_part{k:04d}"
                    part.write_bytes(chunk)
                    parts.append(part)
                    uploads.append((part, part.name))
                    k += 1
        self._python(f"import os; os.makedirs({f'{REMOTE}/{base}/lora'!r}, exist_ok=True)\n")
        for i, (local, remote) in enumerate(uploads, 1):
            if cancelled():
                return None
            on_stage(f"声を上げています({i}/{len(uploads)})")
            self._upload(local, f"{base}/{remote}")
        for part in parts:
            part.unlink()
        self._voices[key] = number
        return number

    def generate(self, items: list[dict], voice_folder: Path, out_dir: Path, *,
                 on_stage, on_item, cancelled) -> None:
        """items(id, text, style)を作る。on_item(id, エラー or None) を1件ごとに呼ぶ。"""
        voice = self._voice(voice_folder, on_stage, cancelled)
        if voice is None:
            return
        rows = []
        for n, item in enumerate(items):
            spoken, caption = apply_style(item["text"], item["style"])
            rows.append({"n": str(n), "spoken": spoken, "caption": caption})
        number = str(self._jobs)
        self._jobs += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"voice": voice, "items": rows})
        fetched: set[str] = set()
        deadline, failures = time.time() + self.max_minutes * 60, 0
        while time.time() < deadline:
            if cancelled():
                if not payload:  # VM に渡したあとなら、残りを作らせない
                    self._python(f"open({f'{REMOTE}/jobs/{number}/cancel'!r}, 'w').close()\n", check=False)
                return
            head = (f"JOB = {number!r}\nPAYLOAD = {payload!r}\nSEEN = {len(fetched)}\n"
                    f"WAIT = {self.pause}\n")
            done = self._python(head + POLL, check=False)
            line = next((x for x in done.stdout.splitlines() if x.startswith("KOE_STATUS ")), None)
            if done.returncode != 0 or line is None:
                failures += 1
                if failures >= 5:
                    raise TrainError("Colab の様子を5回続けて確認できませんでした")
                time.sleep(self.pause)
                continue
            failures, payload = 0, ""
            answer = json.loads(line.removeprefix("KOE_STATUS "))
            job, worker = answer["job"], answer["worker"]
            on_stage("作っています" if job else worker.get("stage") or "準備中")
            for n in job.get("files", []):
                if n in fetched or cancelled():
                    continue
                item = items[int(n)]
                self.colab("download", "-s", self.name, f"{REMOTE}/jobs/{number}/out/{n}.wav",
                           str(out_dir / f"{item['id']}.wav"))
                fetched.add(n)
                on_item(item["id"], None)
            for n, error in job.get("failed", {}).items():
                if n not in fetched:
                    fetched.add(n)
                    on_item(items[int(n)]["id"], error)
            if job.get("done") and not cancelled():
                return
            if worker.get("done") or not answer["alive"]:
                raise TrainError(f"Colab での生成が失敗しました: {worker.get('error') or '途中で終了'}\n"
                                 f"{'' if worker.get('error') else answer.get('log', '')[-800:]}")
        raise TrainError("時間がかかりすぎたので中止しました")

    def close(self, on_stage=lambda s: None) -> None:
        """自分のセッションを止め、一覧から消えたことまで確かめる。確かめられなければ TrainError。"""
        self.ready = False
        if self._work:
            shutil.rmtree(self._work, ignore_errors=True)
        if not self._record.exists():  # 借りていない
            return
        on_stage("Colab を止めています")
        if not stop_session(self.colab, self.name, self.endpoint, 5.0):
            raise TrainError(f"停止を確認できません。`colab stop -s {self.name}` で止めてください")
        self._record.unlink(missing_ok=True)


__all__ = ["ColabSession", "cleanup_leftover"]
