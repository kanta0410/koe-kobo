"""最初の1回だけ、必要な重みを全部取る。そのあとは通信なしで動く。"""
import sys
from pathlib import Path

from . import paths  # HF_HOME を先に決める

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> None:
    from fetch_model import fetch
    from huggingface_hub import hf_hub_download

    print("1/3 声のモデル(約2.3GB)", flush=True)
    for attempt in range(1, 6):
        try:
            fetch(paths.model_dir(), lambda s: print(s, flush=True))
            break
        except OSError as e:
            if attempt == 5:
                raise
            print(f"もう一度試します({e})", flush=True)
    print("2/3 音声の部品(約0.4GB)", flush=True)
    hf_hub_download("Aratako/Semantic-DACVAE-Japanese-32dim", "weights.pth")
    print("3/3 透かし(AI が作った音声の目印)", flush=True)
    from irodori_tts.watermark import SilentCipherWatermarker

    if not SilentCipherWatermarker(device="cpu").ready:
        sys.exit("透かしの部品を取れませんでした。通信を確かめて、もう一度実行してください")
    print("準備ができました", flush=True)


if __name__ == "__main__":
    main()
