"""アプリが異常終了しても、借りた T4 を止める見張り。remote.py がセッションごとに1つ動かす。

python -m koe.watchdog <アプリのプロセス番号> <セッション名>
アプリが普通に止めたら(記録が消えたら)、何もせず終わる。
"""
import os
import sys
import time

from . import remote
from .train import Colab, find_colab, stop_session


def watch(owner: int, session: str) -> None:
    pause = float(os.environ.get("KOE_WATCHDOG_PAUSE", "5"))
    record = remote._records() / session
    endpoint = None
    while remote._alive(owner):
        if not record.exists():
            return
        time.sleep(pause)
    if not record.exists():
        return
    endpoint = remote._read_record(record)[1]
    stopped = stop_session(Colab(find_colab()), session, endpoint, pause)
    # 借りる途中で落ちると、止めたあとに VM ができることがある。少し待ってもう一度止める
    time.sleep(pause * 18)
    if stop_session(Colab(find_colab()), session, endpoint, pause) and stopped:
        record.unlink(missing_ok=True)


if __name__ == "__main__":
    watch(int(sys.argv[1]), sys.argv[2])
