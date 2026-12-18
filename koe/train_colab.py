"""Colab の VM で動く側。koe/train.py がこのファイルを VM に上げて実行する。

/content/koe/part* (録音の zip を分けたもの) -> 文字起こし -> LoRA 学習 -> /content/koe/lora.zip
進み具合は status.json に書く。先頭の import は標準ライブラリだけ
(文字起こしは Irodori-TTS の環境で `--prep` として呼び直す)。
"""
import json
import subprocess
import sys
import traceback
import zipfile
from pathlib import Path

WORK = Path("/content/koe")
REPO = Path("/content/Irodori-TTS")
REPO_URL = "https://github.com/Aratako/Irodori-TTS.git"
COMMIT = "7b511d3b3dda66a0e66b50e7c20a8e6b4229c8a1"
BASE_MODEL = "Aratako/Irodori-TTS-v5-Small"
STEPS = 200
MIN_CLIPS, MIN_SECONDS = 8, 60


def group_words(words, min_sec=4.0, max_sec=13.0, long_gap=1.6, short_gap=0.5):
    """(開始, 終了, 文字) の並びを、学習に向く長さの (開始, 終了, 文) にまとめる。"""
    groups, current = [], []
    for start, end, text in words:
        if current:
            first, last = current[0][0], current[-1][1]
            gap = start - last
            sentence_end = current[-1][2].rstrip().endswith(("。", "?", "!", "?", "!"))
            if (gap >= long_gap or end - first > max_sec
                    or (last - first >= min_sec and (sentence_end or gap >= short_gap))):
                groups.append(current)
                current = []
        current.append((start, end, text))
    if current:
        groups.append(current)
    rows = [(g[0][0], g[-1][1], "".join(w[2] for w in g).strip()) for g in groups]
    return [r for r in rows if r[2] and r[1] - r[0] >= 1.0]


def prepare_clips():
    """録音を文ごとに切り、文字起こしと対にして train.jsonl を作る。"""
    import soundfile as sf
    import torch  # noqa: F401  先に読み込むと、同梱の CUDA 部品(libcublas)が見つかる
    from faster_whisper import WhisperModel

    model = WhisperModel("large-v3", device="cuda", compute_type="float16")
    (WORK / "clips").mkdir(exist_ok=True)
    rows = []
    for source in sorted((WORK / "raw").iterdir()):
        wav = WORK / "clips" / f"{source.stem}.full.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(source),
                        "-vn", "-ac", "1", "-ar", "48000", str(wav)], check=True)
        audio, rate = sf.read(wav, dtype="float32")
        segments, _ = model.transcribe(str(wav), language="ja", word_timestamps=True,
                                       condition_on_previous_text=False, vad_filter=True)
        words = [(w.start, w.end, w.word) for s in segments for w in (s.words or [])]
        groups = group_words(words)
        for k, (start, end, text) in enumerate(groups):
            # 前後に少し余白を足す。隣の文には食い込ませない
            left = (groups[k - 1][1] + start) / 2 if k else 0.0
            right = (end + groups[k + 1][0]) / 2 if k + 1 < len(groups) else len(audio) / rate
            a, b = max(left, start - 0.15), min(right, end + 0.25)
            path = WORK / "clips" / f"{source.stem}_{k:03d}.wav"
            sf.write(path, audio[int(a * rate):int(b * rate)], rate)
            rows.append({"audio": str(path), "text": text, "speaker": "me", "sec": round(b - a, 2)})
        wav.unlink()
    total = sum(r["sec"] for r in rows)
    print(f"clips={len(rows)} seconds={total:.0f}", flush=True)
    if len(rows) < MIN_CLIPS or total < MIN_SECONDS:
        raise SystemExit(f"録音が足りません(聞き取れたのは {len(rows)} 文・{total:.0f} 秒。"
                         f"{MIN_CLIPS} 文・{MIN_SECONDS} 秒以上が必要)")
    (WORK / "train.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def set_status(stage, done=False, ok=False, error=""):
    temp = WORK / "status.tmp"
    temp.write_text(json.dumps({"stage": stage, "done": done, "ok": ok, "error": error}),
                    encoding="utf-8")
    temp.replace(WORK / "status.json")


def run(*command, cwd=None):
    print("$", " ".join(map(str, command)), flush=True)
    subprocess.run([str(c) for c in command], cwd=cwd, check=True)


def unpack():
    data = WORK / "data.zip"
    with data.open("wb") as out:
        for part in sorted(WORK.glob("part*")):
            out.write(part.read_bytes())
            part.unlink()
    (WORK / "raw").mkdir(exist_ok=True)
    with zipfile.ZipFile(data) as z:
        z.extractall(WORK / "raw")  # 名前は PC 側で連番にしてある


def train():
    set_status("録音を展開")
    unpack()
    run("nvidia-smi", "--query-gpu=name,memory.total", "--format=csv")

    set_status("学習の環境を準備(数分)")
    if not REPO.is_dir():
        run("git", "clone", "-q", REPO_URL, REPO)
    run("git", "checkout", "-q", COMMIT, cwd=REPO)
    run(sys.executable, "-m", "pip", "install", "-q", "uv")
    run("uv", "sync", "-q", "--extra", "cu128", cwd=REPO)
    python = REPO / ".venv" / "bin" / "python"
    run("uv", "pip", "install", "-q", "--python", python, "faster-whisper", "av<17")  # av 17 は文字起こしが落ちる

    set_status("文字起こし")
    run(python, Path(__file__).resolve(), "--prep", cwd=REPO)

    set_status("学習データの変換")
    run(python, "prepare_manifest.py", "--dataset", "json",
        "--data-files", f"train={WORK / 'train.jsonl'}", "--split", "train",
        "--audio-column", "audio", "--text-column", "text", "--speaker-column", "speaker",
        "--max-seconds", "60", "--output-manifest", WORK / "manifest.jsonl",
        "--latent-dir", WORK / "latents", "--device", "cuda", cwd=REPO)

    set_status(f"LoRA を {STEPS} ステップ学習")
    base = subprocess.run(
        [str(python), "-c", "from huggingface_hub import snapshot_download as d;"
                            f"print(d('{BASE_MODEL}'))"],
        capture_output=True, text=True, check=True).stdout.strip().splitlines()[-1]
    # 学習率は前回うまくいった回の200ステップ目までと同じ(準備100 + 一定100)
    run(python, "train.py", "--config", "configs/train_v5_small_lora.yaml",
        "--manifest", WORK / "manifest.jsonl", "--init-checkpoint", f"{base}/model.safetensors",
        "--output-dir", WORK / "train_out", "--num-workers", "4", "--batch-size", "4",
        "--gradient-accumulation-steps", "1", "--max-steps", STEPS, "--warmup-steps", "100",
        "--stable-steps", "100", "--save-every", STEPS, "--log-every", "25",
        "--valid-ratio", "0", cwd=REPO)

    set_status("まとめ")
    lora = WORK / "train_out" / "checkpoint_final"
    if not (lora / "adapter_config.json").is_file():
        raise RuntimeError("学習の結果(adapter_config.json)がありません")
    with zipfile.ZipFile(WORK / "lora.zip", "w") as z:
        for path in sorted(lora.iterdir()):
            if path.is_file():
                z.write(path, path.name)
        z.write(WORK / "train.jsonl", "transcripts.jsonl")


def main():
    if "--prep" in sys.argv:
        prepare_clips()
        return
    try:
        train()
    except BaseException as e:
        traceback.print_exc()
        set_status("失敗", done=True, error=f"{type(e).__name__}: {e}"[:500])
        raise
    set_status("完了", done=True, ok=True)


if __name__ == "__main__":
    main()
