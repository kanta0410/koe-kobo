"""偽の colab。VM を FAKE_DIR の中のフォルダで真似る(本物の Colab にはつながない)。

exec に渡されたコードは、/content/koe と /proc を読み替えて実際に動かす。
裏の作る側は、本物の remote_worker.serve を別プロセスで動かし、音声の部分だけ差し替える。
FAKE_MODE=stop で停止の失敗、FAKE_MODE=worker で作る側の起動の失敗を起こす。
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("FAKE_DIR", "."))
OTHER = "[video] m-s-other | Hardware: T4 | Shape: Standard | Variant: GPU"


def vm() -> Path:
    return ROOT / "vm"


def local(remote: str) -> Path:
    return vm() / remote.removeprefix("/content/koe/")


def value(args, flag):
    return args[args.index(flag) + 1]


def worker() -> None:
    """作る側。session のファイルが消えたら(= VM が止まった)終わる。"""
    sys.path.insert(0, str(APP))
    from koe import remote_worker

    write = remote_worker.write_json

    def patient_write(path, value):  # Windows は、読まれている最中のファイルを置き換えられない(Linux の VM では起きない)
        for _ in range(100):
            try:
                return write(path, value)
            except PermissionError:
                time.sleep(0.02)
        write(path, value)

    remote_worker.write_json = patient_write

    def synthesize(item, voice, out):
        next(voice.glob("source.*"))  # 声が届いていること
        time.sleep(float(os.environ.get("FAKE_SYNTH", "0")))
        if "失敗して" in item["spoken"]:
            raise RuntimeError("boom")
        out.write_bytes(b"RIFF" + item["spoken"].encode("utf-8"))

    def watch():
        born = (ROOT / "session").read_text(encoding="utf-8")
        while (ROOT / "session").exists() and (ROOT / "session").read_text(encoding="utf-8") == born:
            time.sleep(0.1)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()
    remote_worker.serve(vm(), synthesize, pause=0.05)


def main(args: list[str]) -> None:
    command = args[0]
    with (ROOT / "calls.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(args, ensure_ascii=False) + "\n")
    state = ROOT / "session"
    if command == "sessions":
        lines = [OTHER]
        if state.exists():
            lines.append(f"[{state.read_text(encoding='utf-8')}] m-s-mine | Hardware: T4 | Variant: GPU")
        print("\n".join(lines))
    elif command == "new":
        shutil.rmtree(vm(), ignore_errors=True)
        vm().mkdir(parents=True)
        state.write_text(value(args, "-s"), encoding="utf-8")
    elif command == "stop":
        if os.environ.get("FAKE_MODE") == "stop":
            sys.exit(1)
        if state.exists() and value(args, "-s") in (state.read_text(encoding="utf-8"), "m-s-mine"):
            state.unlink()
        else:
            sys.exit(1)
    elif command in ("upload", "download", "exec") and not (
            state.exists() and value(args, "-s") == state.read_text(encoding="utf-8")):
        sys.exit(1)  # 止まった(回収された)VM には届かない
    elif command == "upload":
        target = local(args[-1])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(args[-2], target)
    elif command == "download":
        shutil.copy(local(args[-2]), args[-1])
    elif command == "exec":
        code = Path(value(args, "-f")).read_text(encoding="utf-8")
        if "subprocess.Popen" in code:
            if os.environ.get("FAKE_MODE") == "worker":
                (vm() / "status.json").write_text(json.dumps({"done": True, "error": "boom"}))
                return
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            child = subprocess.Popen([sys.executable, __file__, "worker"], creationflags=flags,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
            proc = ROOT / "proc" / str(child.pid)
            proc.mkdir(parents=True, exist_ok=True)
            (proc / "stat").write_text(f"{child.pid} (python) S 1", encoding="utf-8")
            (vm() / "pid").write_text(str(child.pid))
            return
        code = code.replace("/content/koe", vm().as_posix()).replace("/proc/", f"{ROOT.as_posix()}/proc/")
        exec(compile(code, "exec.py", "exec"), {})
    else:
        sys.exit(99)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    worker() if sys.argv[1] == "worker" else main(sys.argv[1:])
