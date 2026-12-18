"""デスクトップの窓で開く。pywebview → Edge のアプリ窓 → 既定のブラウザ、の順に試す。

python -m koe.desktop
"""
import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path

from . import paths
from .server import Server, serve

TITLE = "こえ工房"


def open_webview(url: str) -> bool:
    """窓が閉じられるまで戻らない。使えなければ False。"""
    try:
        import webview

        # text_select の既定は False で、指示文や台本を選べなくなる
        webview.create_window(TITLE, url, width=1100, height=820, min_size=(900, 600),
                              text_select=True)
        webview.start()
        return True
    except Exception as e:
        print(f"pywebview を使えません: {e}", flush=True)
        return False


def find_edge() -> str | None:
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if base := os.environ.get(key):
            exe = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if exe.is_file():
                return str(exe)
    return shutil.which("msedge")


def open_edge(url: str) -> bool:
    edge = find_edge()
    if not edge:
        return False
    # 専用の置き場にすると別のプロセスになり、窓が閉じたことが分かる
    profile = paths.output_dir() / ".edge-profile"
    started = time.monotonic()
    try:
        subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                          "--window-size=1100,820"]).wait()
    except OSError:
        return False
    if time.monotonic() - started < 5:  # すでに開いている Edge に引き継がれた
        wait_forever()
    return True


def wait_forever() -> None:
    print("終わるには Ctrl+C を押してください", flush=True)
    while True:
        time.sleep(1)


def main() -> None:
    server: Server = serve()
    print(server.url, flush=True)
    try:
        if not (open_webview(server.url) or open_edge(server.url)):
            webbrowser.open(server.url)
            wait_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.service.close()  # Colab を借りていたら、止めてから終わる
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
