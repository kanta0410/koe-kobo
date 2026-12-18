"""声のパック(.koevoice)。学習した声を、別の PC に渡すための zip。

python -m koe.pack export 名前 [保存先]
python -m koe.pack import ファイル.koevoice
中身は声そのもの。声の本人の許可がある相手にだけ渡す。
"""
import io
import json
import shutil
import sys
import zipfile

from . import paths, voices

FORMAT = 1
MAX_UNPACKED = 500 * 1024 * 1024
LORA_FILES = {"adapter_config.json", "adapter_model.safetensors", "config.json",
              "irodori_lora_metadata.json"}


def _allowed(name: str) -> bool:
    """パックに入っていてよい名前だけを通す(フォルダの外への書き出しを防ぐ)。"""
    if name.startswith("lora/"):
        return name[5:] in LORA_FILES
    return name == "consent.json" or (name.startswith("ref.") and name[3:].lower() in voices.AUDIO_EXT)


def export_voice(name: str, dest=None):
    folder = voices.voice_dir(name)
    dest = dest or paths.output_dir() / f"{folder.name}.koevoice"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as z:
        z.writestr("voice.json", json.dumps({"format": FORMAT, "name": folder.name}, ensure_ascii=False))
        for p in sorted(folder.rglob("*")):
            inner = p.relative_to(folder).as_posix()
            if p.is_file() and _allowed(inner):
                z.write(p, inner)
    return dest


def import_voice(data: bytes, consent: bool, overwrite: bool = False) -> dict:
    if consent is not True:
        raise ValueError("声の本人の許可があるパックだけ読み込めます。確認欄にチェックしてください")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        meta = json.loads(z.read("voice.json"))
        name = voices.safe_name(str(meta["name"]))
        version = meta["format"]
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError, TypeError) as e:
        raise ValueError("声のパックではないか、壊れています") from e
    if version != FORMAT:
        raise ValueError("このパックは、新しい版のこえ工房で作られています")
    files = [i for i in z.infolist() if _allowed(i.filename)]
    if not any(i.filename.startswith("ref.") for i in files):
        raise ValueError("パックに参照音声がありません")
    if sum(i.file_size for i in files) > MAX_UNPACKED:
        raise ValueError("パックが大きすぎます")
    folder = paths.voices_dir() / name
    if folder.exists() and not overwrite:
        raise ValueError(f"同じ名前の声があります: {name}")
    temp = paths.voices_dir() / f"{name}.importing"  # "." 入りの名前は声の名前に使えないので重ならない
    shutil.rmtree(temp, ignore_errors=True)
    for info in files:
        target = temp / info.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(z.read(info))
    shutil.rmtree(folder, ignore_errors=True)
    temp.rename(folder)
    return {"name": name, "lora": voices.has_lora(folder)}


def main(argv: list[str]) -> None:
    from pathlib import Path

    if len(argv) >= 2 and argv[0] == "export":
        print(export_voice(argv[1], Path(argv[2]) if len(argv) > 2 else None))
    elif len(argv) >= 2 and argv[0] == "import":
        if input("この声の本人の許可がありますか? (yes/no) ").strip() != "yes":
            sys.exit("読み込みませんでした")
        print(import_voice(Path(argv[1]).read_bytes(), True))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
