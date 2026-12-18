"""追加学習(任意)。利用者自身の Google アカウントの Colab で LoRA を作り、手元に取り戻す。

    python -m koe.train --voice 名前 --clips 録音のフォルダ [--yes]

new -> 録音を上げる -> VM の裏で学習 -> 見に行く -> lora を取得 -> stop(必ず) -> 止まったことを確認。
止めるのは自分が作ったセッションだけ。`stop --all` と `pay` は使わない。
"""
import argparse
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from . import paths, voices

REMOTE = "/content/koe"
VM_SCRIPT = Path(__file__).with_name("train_colab.py")
PART_BYTES = 20 * 1024 * 1024  # 1回の upload は丸ごと base64 になるので分けて送る
MAX_TOTAL_BYTES = 1024 * 1024 * 1024

NOTICE = """
追加学習を始めます。始める前に確かめてください。
  - 録音 {count} 本({size:.0f} MB)が、あなたの Google アカウントの Colab(クラウド)に上がります。
  - Colab で T4 GPU を借り、計算ユニット(またはその無料枠)を使います。
  - 学習が終わると(失敗しても)GPU は止め、VM の録音は VM と一緒に消えます。
  - 自分の声か、本人の許可がある声の録音だけを使ってください。
"""

LAUNCH = """\
import subprocess, sys
p = subprocess.Popen([sys.executable, "/content/koe/train_colab.py"],
                     stdout=open("/content/koe/run.log", "w"), stderr=subprocess.STDOUT,
                     start_new_session=True)
open("/content/koe/pid", "w").write(str(p.pid))
"""

POLL = """\
import json
def read(path):
    try:
        return open(path, errors="replace").read()
    except OSError:
        return ""
status = json.loads(read("/content/koe/status.json") or "{}")
stat = read("/proc/" + (read("/content/koe/pid") or "none") + "/stat")
status["alive"] = bool(stat) and stat.rsplit(")", 1)[-1].split()[0] != "Z"
if not status.get("ok"):
    status["log"] = read("/content/koe/run.log")[-3000:]
print("KOE_STATUS " + json.dumps(status))
"""


class TrainError(RuntimeError):
    pass


def find_colab() -> list[str]:
    """colab CLI の呼び方。KOE_COLAB で差し替えられる(.py ならこの Python で動かす)。"""
    chosen = os.environ.get("KOE_COLAB")
    if not chosen:
        local = paths.APP / ".venv" / "Scripts" / "colab.exe"
        chosen = str(local) if local.is_file() else shutil.which("colab")
    if not chosen:
        raise TrainError("colab コマンドがありません。`uv tool install google-colab-cli==0.8.1` で入れてください")
    return [sys.executable, chosen] if chosen.endswith(".py") else [chosen]


class Colab:
    def __init__(self, command: list[str]):
        self.command = command

    def __call__(self, *args, check=True, timeout=900, shielded=False):
        # shielded: 後片付けの呼び出しは、Ctrl+C を押し直されても止まらないようにする
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if shielded and os.name == "nt" else 0
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)  # pythonw から黒い窓を出さない
        done = subprocess.run(
            [*self.command, *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, creationflags=flags,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        if check and done.returncode != 0:
            detail = (done.stdout + done.stderr).strip()[-1500:]
            raise TrainError(f"colab {args[0]} が失敗しました(exit {done.returncode})\n{detail}")
        return done


def endpoints(listing: str) -> dict[str, str]:
    """`colab sessions` の出力を {endpoint: 名前} にする。行の形: [名前] endpoint | ..."""
    found = {}
    for line in listing.splitlines():
        if line.startswith("[") and not line.startswith("[colab]") and "] " in line:
            name, rest = line[1:].split("] ", 1)
            if rest.split():
                found[rest.split()[0]] = name
    return found


def stop_session(colab: Colab, session: str, endpoint: str | None, pause: float) -> bool:
    """自分のセッションを止め、一覧から消えたことまで確かめる。確かめられなければ False。"""
    def listing():
        return colab("sessions", check=False, timeout=300, shielded=True)

    for attempt in range(3):
        try:
            colab("stop", "-s", session, check=False, timeout=300, shielded=True)
            listed = listing()
            if endpoint and endpoint in endpoints(listed.stdout):  # 手元の記録だけ消えて VM が残った場合
                colab("stop", "-s", endpoint, check=False, timeout=300, shielded=True)
                listed = listing()
            if (listed.returncode == 0 and session not in listed.stdout
                    and not (endpoint and endpoint in listed.stdout)):
                return True
        except Exception as e:
            print(f"停止の確認に失敗: {e}", file=sys.stderr, flush=True)
        if attempt < 2:
            time.sleep(pause)
    return False


def find_clips(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise TrainError(f"録音のフォルダがありません: {folder}")
    clips = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in voices.AUDIO_EXT)
    if not clips:
        raise TrainError(f"録音(wav, m4a, mp3 など)がありません: {folder}")
    if sum(p.stat().st_size for p in clips) > MAX_TOTAL_BYTES:
        raise TrainError("録音が大きすぎます(合計 1GB まで)")
    return clips


def confirmed(yes: bool) -> bool:
    if yes:
        return True
    try:
        return input("続けますか? [yes/N]: ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def pack(clips: list[Path], work: Path) -> list[Path]:
    """録音を連番の名前で zip にし(元のファイル名は送らない)、小分けにする。"""
    archive = work / "data.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as z:
        for n, clip in enumerate(clips, 1):
            z.write(clip, f"{n:04d}{clip.suffix.lower()}")
    parts = []
    with archive.open("rb") as f:
        while chunk := f.read(PART_BYTES):
            part = work / f"part{len(parts):04d}"
            part.write_bytes(chunk)
            parts.append(part)
    archive.unlink()
    return parts


def remote_python(colab: Colab, session: str, work: Path, code: str, check=True):
    script = work / "exec.py"
    script.write_text(code, encoding="utf-8")
    return colab("exec", "-s", session, "-f", str(script), "--timeout", "120",
                 check=check, timeout=600)


def wait_for_training(colab: Colab, session: str, work: Path, pause: float, max_minutes: float):
    deadline = time.time() + max_minutes * 60
    stage, failures = None, 0
    while time.time() < deadline:
        done = remote_python(colab, session, work, POLL, check=False)
        line = next((x for x in done.stdout.splitlines() if x.startswith("KOE_STATUS ")), None)
        if done.returncode != 0 or line is None:
            failures += 1
            if failures >= 5:
                raise TrainError("Colab の様子を5回続けて確認できませんでした")
        else:
            failures = 0
            status = json.loads(line.removeprefix("KOE_STATUS "))
            if status.get("stage") != stage:
                stage = status.get("stage")
                print(f"  {dt.datetime.now():%H:%M} {stage}", flush=True)
            if status.get("ok"):
                return
            if status.get("done") or not status.get("alive"):
                raise TrainError(f"Colab での学習が失敗しました: {status.get('error') or '途中で終了'}\n"
                                 f"--- ログの末尾 ---\n{status.get('log', '')}")
        time.sleep(pause)
    raise TrainError(f"{max_minutes:.0f} 分で終わらなかったので中止します")


def install_lora(archive: Path, voice_folder: Path) -> Path:
    """取得した zip を voices/<名前>/lora/ に入れる。そろっていなければ前の結果を残す。"""
    staging, target = voice_folder / "lora.new", voice_folder / "lora"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                name = Path(info.filename).name  # VM 側の名前でフォルダの外へ書かない
                if name and not info.is_dir():
                    (staging / name).write_bytes(z.read(info))
        if not (staging / "adapter_config.json").is_file():
            raise TrainError("取得した結果に adapter_config.json がありません")
        shutil.rmtree(target, ignore_errors=True)
        staging.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def train(voice_folder: Path, clips: list[Path], colab: Colab,
          pause: float = 30.0, max_minutes: float = 90.0) -> int:
    session = f"koe-train-{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    paths.output_dir().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".train-", dir=paths.output_dir()) as temp:
        work = Path(temp)
        parts = pack(clips, work)
        # ログインできていなければ、ここで分かる(GPU はまだ借りていない)
        before = endpoints(colab("sessions", timeout=300).stdout)

        ok, endpoint, borrowed, stopped = False, None, False, False
        try:
            print(f"T4 を借ります(セッション名: {session})", flush=True)
            colab("new", "-s", session, "--gpu", "T4")
            borrowed = True
            listed = colab("sessions", check=False, timeout=300).stdout
            endpoint = next((e for e, n in endpoints(listed).items() if n == session), None)

            print(f"録音を上げます({len(parts)} 個に分割)", flush=True)
            remote_python(colab, session, work, f"import os; os.makedirs({REMOTE!r}, exist_ok=True)\n")
            colab("upload", "-s", session, str(VM_SCRIPT), f"{REMOTE}/train_colab.py")
            for part in parts:
                colab("upload", "-s", session, str(part), f"{REMOTE}/{part.name}")

            remote_python(colab, session, work, LAUNCH)
            wait_for_training(colab, session, work, pause, max_minutes)

            print("結果を取得します", flush=True)
            result = work / "lora.zip"
            colab("download", "-s", session, f"{REMOTE}/lora.zip", str(result))
            saved = install_lora(result, voice_folder)
            ok = True
        finally:
            print("Colab を止めます", flush=True)
            stopped = stop_session(colab, session, endpoint, min(pause, 10.0))
            if stopped:
                print("停止を確認しました", flush=True)
            else:
                print(f"\n!!! 停止を確認できません。今すぐ `colab sessions` で {session}"
                      f"{f' ({endpoint})' if endpoint else ''} を確かめ、残っていれば "
                      f"`colab stop -s {session}` で止めてください !!!", file=sys.stderr, flush=True)
            if not borrowed:
                warn_unknown(colab, before)

    if ok:
        print(f"追加学習の結果を保存しました: {saved}")
    return 0 if ok and stopped else 1


def warn_unknown(colab: Colab, before: dict[str, str]) -> None:
    """借りる途中で切れると、名前のない VM が残ることがある。自分のものと言い切れないので止めずに知らせる。"""
    try:
        listed = colab("sessions", check=False, timeout=300, shielded=True).stdout
    except Exception:
        return
    for endpoint, name in endpoints(listed).items():
        if name == "?" and endpoint not in before:
            print(f"!!! 持ち主の分からない新しい VM があります: {endpoint}。心当たりがなければ "
                  f"`colab stop -s {endpoint}` で止めてください", file=sys.stderr, flush=True)


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m koe.train", description="声の追加学習(Colab を使う)")
    parser.add_argument("--voice", required=True, help="登録済みの声の名前")
    parser.add_argument("--clips", required=True, type=Path, help="本人の録音が入ったフォルダ(合計10分以上が目安)")
    parser.add_argument("--yes", action="store_true", help="確認を省く(利用者が同意したときだけ)")
    parser.add_argument("--max-minutes", type=float, default=90, help="学習を待つ上限(分)")
    args = parser.parse_args(argv)
    try:
        voice_folder = voices.voice_dir(args.voice)  # 登録(=本人の許可の確認)済みの声だけ
        clips = find_clips(args.clips)
        print(NOTICE.format(count=len(clips), size=sum(p.stat().st_size for p in clips) / 1e6))
        if not confirmed(args.yes):
            print("中止しました。何も送っていません。")
            return 2
        colab = Colab(find_colab())
        for name in ("SIGTERM", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), _interrupt)
        pause = float(os.environ.get("KOE_TRAIN_POLL", "30"))
        return train(voice_folder, clips, colab, pause, args.max_minutes)
    except KeyboardInterrupt:
        print("中断しました。上の停止の結果を確かめてください。", file=sys.stderr)
        return 130
    except (TrainError, ValueError, OSError, subprocess.TimeoutExpired, zipfile.BadZipFile) as e:
        print(f"失敗: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
