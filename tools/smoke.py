"""入れた直後の確認。本物のエンジンで1文を作る。声はモデル配布元の見本(本人の声は使わない)。"""
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from koe import voices  # noqa: E402
from koe.service import Service  # noqa: E402

SAMPLE = "https://huggingface.co/Aratako/Irodori-TTS-v5-Small/resolve/main/samples/clone_ref1.wav"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if not any(v["name"] == "見本" for v in voices.list_voices()):
        with urllib.request.urlopen(SAMPLE, timeout=60) as r:
            voices.add_voice("見本", "sample.wav", r.read(), True)
    service = Service()
    start = time.time()
    job = service.wait(service.speak("こんにちは。読み上げの確認です。", "見本"), timeout=1800)
    item = job["items"][0]
    if item["status"] != "done":
        sys.exit(f"失敗: {item['error'] or job['status']}")
    size = (Path(job["folder"]) / item["file"]).stat().st_size
    if size < 10_000:
        sys.exit(f"失敗: 音声が小さすぎます({size} バイト)")
    print(f"OK {time.time() - start:.0f}秒 {size} バイト {job['folder']}")


if __name__ == "__main__":
    main()
