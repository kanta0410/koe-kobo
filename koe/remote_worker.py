"""Colab の VM で動く側。モデルを1回だけ読み込み、jobs/ に届いた台本を順に音声にする。

jobs/<番号>/job.json   {"voice": 声の番号, "items": [{"n", "spoken", "caption"}]}(手元が書く)
jobs/<番号>/status.json {"files": [...], "failed": {...}, "done": bool}(ここが書く)
jobs/<番号>/cancel     あれば残りを作らない
voices/<声の番号>/     source.*(参照音声)と、あれば lora_part*(追加学習)
status.json            {"stage", "done", "ok", "error"}(全体の様子)
"""
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

WORK = Path("/content/koe")
REPO = Path("/content/Irodori-TTS")
COMMIT = "7b511d3b3dda66a0e66b50e7c20a8e6b4229c8a1"


def write_json(path: Path, value) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    temp.replace(path)


def status(work: Path, stage: str, done=False, ok=False, error="", **progress):
    path = work / "status.json"
    if not progress and path.is_file():  # 旧い形の進み(files, failed)は消さない
        old = json.loads(path.read_text(encoding="utf-8"))
        progress = {k: old[k] for k in ("files", "failed") if k in old}
    write_json(path, {"stage": stage, "done": done, "ok": ok, "error": error, **progress})


def run_old_layout(work: Path, synthesize) -> None:
    """0.3.0 の手元(開いたままのアプリ)向け。items.json を1回作って終わる。

    手元は作る側のスクリプトを毎回ディスクから読むので、更新した直後は旧い手元がこのファイルを上げる。
    """
    files: list[str] = []
    failed: dict[str, str] = {}
    (work / "out").mkdir(exist_ok=True)
    for item in json.loads((work / "items.json").read_text(encoding="utf-8")):
        status(work, "作っています", files=files, failed=failed)
        try:
            synthesize(item, work, work / "out" / f"{item['n']}.wav")
            files.append(item["n"])
        except Exception as e:
            failed[item["n"]] = f"{type(e).__name__}: {e}"[:300]
    status(work, "作っています", files=files, failed=failed)


def run(*command, cwd=None):
    subprocess.run([str(c) for c in command], cwd=cwd, check=True)


def pending_jobs(work: Path) -> list[Path]:
    found = []
    for spec in (work / "jobs").glob("*/job.json"):
        state = spec.with_name("status.json")
        if not state.is_file() or not json.loads(state.read_text(encoding="utf-8"))["done"]:
            found.append(spec.parent)
    return sorted(found, key=lambda p: int(p.name))


def run_job(job: Path, voice: Path, synthesize) -> None:
    files: list[str] = []
    failed: dict[str, str] = {}

    def report(done=False):
        write_json(job / "status.json", {"files": files, "failed": failed, "done": done})

    report()
    (job / "out").mkdir(exist_ok=True)
    for item in json.loads((job / "job.json").read_text(encoding="utf-8"))["items"]:
        if (job / "cancel").exists():
            break
        try:
            synthesize(item, voice, job / "out" / f"{item['n']}.wav")
            files.append(item["n"])
        except Exception as e:
            failed[item["n"]] = f"{type(e).__name__}: {e}"[:300]
        report()
    report(done=True)


def serve(work: Path, synthesize, pause: float = 0.3) -> None:
    """quit ができるまで、届いた台本を作り続ける。"""
    if (work / "items.json").is_file():
        return run_old_layout(work, synthesize)
    status(work, "準備できました")
    while not (work / "quit").exists():
        jobs = pending_jobs(work)
        if not jobs:
            time.sleep(pause)
            continue
        spec = json.loads((jobs[0] / "job.json").read_text(encoding="utf-8"))
        run_job(jobs[0], work / "voices" / str(spec["voice"]), synthesize)


def load_model():
    """Irodori の環境の Python で動く。(item, 声のフォルダ, 出力先) を受ける関数を返す。"""
    import soundfile as sf
    import torch
    from huggingface_hub import snapshot_download
    sys.path.insert(0, str(REPO))  # 本体は venv に入らないので、置き場を読み込み先に足す
    from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey, SamplingRequest

    status(WORK, "モデルを読み込み中")
    base = snapshot_download("Aratako/Irodori-TTS-v5-Small")
    precision = "bf16" if torch.cuda.is_bf16_supported() else "fp32"
    runtime = InferenceRuntime.from_key(RuntimeKey(
        checkpoint=f"{base}/model.safetensors", model_device="cuda", codec_device="cuda",
        model_precision=precision))

    def synthesize(item: dict, voice: Path, out: Path) -> None:
        ref = voice / "ref.wav"
        if not ref.is_file():
            source = next(voice.glob("source.*"))
            run("ffmpeg", "-y", "-loglevel", "error", "-i", source, "-ac", "1", "-ar", "48000", ref)
        lora = voice / "lora"
        parts = sorted(voice.glob("lora_part*"))
        if parts:
            with (lora / "adapter_model.safetensors").open("wb") as joined:
                for part in parts:
                    joined.write(part.read_bytes())
                    part.unlink()
        adapter = str(lora) if (lora / "adapter_model.safetensors").is_file() else None
        result = runtime.synthesize(SamplingRequest(
            text=item["spoken"], style_caption=item["caption"], ref_wav=str(ref),
            lora_adapter=adapter, seed=1234), log_fn=None)
        sf.write(str(out), result.audio.detach().cpu().float().squeeze().numpy(), result.sample_rate)

    return synthesize


def main():
    if "--gen" in sys.argv:
        try:
            serve(WORK, load_model())
        except BaseException:
            (WORK / "gen_error.txt").write_text(traceback.format_exc()[-1200:], encoding="utf-8")
            raise
        return
    try:
        status(WORK, "GPU の環境を準備中(3〜5分)")
        if not REPO.is_dir():
            run("git", "clone", "-q", "https://github.com/Aratako/Irodori-TTS.git", REPO)
        run("git", "checkout", "-q", COMMIT, cwd=REPO)
        run(sys.executable, "-m", "pip", "install", "-q", "uv")
        run("uv", "sync", "-q", "--extra", "cu128", cwd=REPO)
        run(REPO / ".venv" / "bin" / "python", Path(__file__).resolve(), "--gen", cwd=REPO)
    except BaseException as e:
        traceback.print_exc()
        detail = WORK / "gen_error.txt"  # 中で起きたエラーを優先して返す
        message = detail.read_text(encoding="utf-8") if detail.is_file() else f"{type(e).__name__}: {e}"[:500]
        status(WORK, "失敗", done=True, error=message)
        raise
    status(WORK, "終了", done=True, ok=True)


if __name__ == "__main__":
    main()
