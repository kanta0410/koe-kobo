"""CPU で1文を作る時間とメモリを測る。使い方: python tools/bench.py 参照音声 [精度:歩数 ...]"""
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from koe import irodori, voices  # noqa: E402

TEXT = "こんにちは。これは、自分の声を使った読み上げの試験です。"


def peak_gb() -> float:
    if platform.system() == "Windows":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("peak_ws", "ws", "a", "b", "c", "d", "e", "f")]

        c = Counters()
        c.cb = ctypes.sizeof(c)
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return c.peak_ws / 1e9
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6


def main() -> None:
    ref = Path(sys.argv[1])
    plans = sys.argv[2:] or ["int8:16"]
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["KOE_HOME_VOICES_TMP"] = tmp
        voice = Path(tmp) / "bench"
        voice.mkdir()
        (voice / f"ref{ref.suffix}").write_bytes(ref.read_bytes())
        assert voices.ref_of(voice)
        engine, loaded = None, None
        for plan in plans:
            precision, steps = plan.split(":")
            if precision != loaded:
                os.environ["KOE_PRECISION"] = precision
                engine, loaded = irodori.IrodoriEngine(), precision
                t0 = time.time()
                engine._load(None)
                load = time.time() - t0
            engine.steps = int(steps)
            out = Path.cwd() / f"bench_{precision}_{steps}.wav"
            t0 = time.time()
            engine.synthesize(TEXT, "ふつう", voice, out)
            seconds = time.time() - t0
            import soundfile as sf
            print(json.dumps({"precision": precision, "steps": int(steps), "load_s": round(load, 1),
                              "synth_s": round(seconds, 1), "audio_s": round(sf.info(str(out)).duration, 2),
                              "peak_gb": round(peak_gb(), 2), "cpus": os.cpu_count()}), flush=True)


if __name__ == "__main__":
    main()
