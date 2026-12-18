"""コマンドから作る入口。自分のパイプライン(動画の自動編集など)に組み込むときに使う。

python -m koe.cli --voice 名前 --script 台本.json [--device colab] [--save フォルダ]
python -m koe.cli --voice 名前 --text "こんにちは" [--style ふつう]
結果は JSON を1つ stdout に出す。全部できたら終了コード 0、そうでなければ 1。
Colab は、この実行が終わると止まる。続けて何度も作るときは MCP サーバー(keep_connected)か画面を使う。
"""
import argparse
import json
import sys
from pathlib import Path

from .service import Service
from .styles import DEFAULT_STYLE, STYLES


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="python -m koe.cli", description="こえ工房のコマンド")
    parser.add_argument("--voice", required=True, help="登録した声の名前")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--script", type=Path, help="台本 JSON のファイル")
    source.add_argument("--text", help="1文だけ作る")
    parser.add_argument("--style", default=DEFAULT_STYLE, choices=list(STYLES), help="--text の型")
    parser.add_argument("--device", default="local", choices=["local", "colab"],
                        help="colab は声と台本が自分の Google アカウントの Colab に上がる")
    parser.add_argument("--save", default="", help="できた wav をまとめて写すフォルダ(絶対パス)")
    args = parser.parse_args(argv)

    out, sys.stdout = sys.stdout, sys.stderr  # エンジンの表示が JSON に混ざらないように
    service = None
    try:
        service = Service()
        if args.script:
            job_id = service.batch(args.script.read_text(encoding="utf-8-sig"), args.voice,
                                   device=args.device)
        else:
            job_id = service.speak(args.text, args.voice, args.style, device=args.device)
        job = service.wait(job_id, timeout=24 * 3600)
        folder = Path(job["folder"])
        result = {"job_id": job_id, "status": job["status"], "done": job["done"],
                  "failed": job["failed"], "folder": job["folder"],
                  "files": [str(folder / it["file"]) for it in job["items"] if it["file"]],
                  "errors": [{"id": it["id"], "error": it["error"]} for it in job["items"] if it["error"]]}
        if args.save and job["done"]:
            result["saved"] = service.save([job_id], args.save)
        print(json.dumps(result, ensure_ascii=False), file=out)
        return 0 if job["done"] == job["total"] else 1
    except (ValueError, OSError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=out)
        return 1
    finally:
        if service:
            service.close()
        sys.stdout = out


if __name__ == "__main__":
    sys.exit(main())
