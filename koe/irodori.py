"""Irodori-TTS v5-Small を CPU で動かす。

重みは fp16 のファイル(fetch_model.py)を読み、行列の掛け算の部分だけ int8 にする。
環境変数: KOE_PRECISION=int8(既定)|fp32、KOE_STEPS(既定 16)
"""
import gc
import importlib.util
import os
from pathlib import Path

from . import paths, voices
from .styles import apply_style


def _decode_to_wav(src: Path, dst: Path) -> None:
    """m4a などを含むどの音声でも、48kHz モノラルの wav にする(ffmpeg 不要)。"""
    import av
    import numpy as np
    import soundfile as sf

    chunks = []
    with av.open(str(src)) as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=48000)
        for frame in container.decode(audio=0):
            chunks += [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
        chunks += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    if not chunks:
        raise ValueError("音声を読めませんでした")
    sf.write(str(dst), np.concatenate(chunks), 48000)


def _load_wav(path):
    """torchaudio.load の代わり。torchcodec と ffmpeg を要らなくする。"""
    import soundfile as sf
    import torch

    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    return torch.from_numpy(data.T.copy()), rate


def _quantize(model):
    """注意機構と MLP の Linear を1枚ずつ int8 にする(一度に全部 fp32 にしないのでメモリが少ない)。"""
    import torch
    from irodori_tts.quantization import _core_quantization_filter
    from torch.ao.nn.quantized.dynamic import Linear as DynamicLinear
    from torch.ao.quantization import default_dynamic_qconfig

    targets = [n for n, m in model.named_modules()
               if type(m) is torch.nn.Linear and _core_quantization_filter(m, n)]
    for name in targets:
        parent_name, _, child = name.rpartition(".")
        parent = model.get_submodule(parent_name)
        layer = getattr(parent, child)
        layer.float()
        layer.qconfig = default_dynamic_qconfig
        setattr(parent, child, DynamicLinear.from_float(layer))
        del layer
    gc.collect()
    return model.float()


class IrodoriEngine:
    name = "irodori"

    def __init__(self):
        self.precision = os.environ.get("KOE_PRECISION", "int8")
        self.steps = int(os.environ.get("KOE_STEPS", "16"))
        self._runtime = None
        self._lora: str | None = None

    def status(self) -> dict:
        missing = [m for m in ("torch", "irodori_tts", "dacvae") if not importlib.util.find_spec(m)]
        if missing:
            message = "準備がまだです。install.ps1 を実行してください"
        elif not (paths.model_dir() / "model.safetensors").is_file():
            message = "重みがありません。install.ps1 を実行してください"
        else:
            return {"name": self.name, "ready": True, "message": "この PC の CPU で作ります"}
        return {"name": self.name, "ready": False, "message": message}

    def _load(self, lora: str | None):
        import torch
        from irodori_tts import audio_io, codec, reference
        from irodori_tts.checkpoint import build_model, load_checkpoint, load_tokenizer
        from irodori_tts.inference_runtime import InferenceRuntime, RuntimeKey

        audio_io.load_audio = reference.load_audio = codec.load_audio = _load_wav
        self._runtime = None
        gc.collect()
        torch.set_num_threads(int(os.environ.get("KOE_THREADS") or max(1, (os.cpu_count() or 2) - 2)))
        ckpt = str(paths.model_dir() / "model.safetensors")
        checkpoint = load_checkpoint(ckpt)
        model = build_model(checkpoint)
        if lora:
            from peft import PeftModel
            model = PeftModel.from_pretrained(model, lora).merge_and_unload()
        model = model.eval()
        model = _quantize(model) if self.precision == "int8" else model.float()
        tokenizer = load_tokenizer(ckpt, model.cfg)
        self._runtime = InferenceRuntime(
            key=RuntimeKey(checkpoint=ckpt, model_device="cpu"), model_cfg=model.cfg,
            train_cfg=checkpoint.train_config, model=model, tokenizer=tokenizer,
            codec=codec.DACVAECodec.load(device="cpu", dtype=torch.float32))
        self._lora = lora

    def synthesize(self, text: str, style: str, voice_dir: Path, out: Path, progress=None) -> None:
        import soundfile as sf
        from irodori_tts.inference_runtime import SamplingRequest

        lora_dir = voice_dir / "lora"
        lora = str(lora_dir) if voices.has_lora(voice_dir) else None
        if self._runtime is None or lora != self._lora:
            self._load(lora)
        source = voices.ref_of(voice_dir)
        ref = voice_dir / "cache.wav"
        if not ref.is_file() or ref.stat().st_mtime < source.stat().st_mtime:
            _decode_to_wav(source, ref)
        spoken, caption = apply_style(text, style)
        result = self._runtime.synthesize(SamplingRequest(
            text=spoken, ref_wav=str(ref), style_caption=caption,
            num_steps=self.steps, seed=1234), log_fn=None,
            step_callback=(lambda done, total: progress(done / max(1, total))) if progress else None)
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), result.audio.detach().cpu().float().squeeze().numpy(), result.sample_rate)
