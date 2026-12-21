"""Загрузка закреплённой версии весов при сборке контейнера."""
import argparse
import hashlib
from pathlib import Path
import shutil
import urllib.request

REVISIONS = {
    "gigaam4": "istupakov/gigaam-v4-onnx/resolve/ca06ac6f19de8e321a12e6a7804fc0975a04d293",
    "openramble": "mikwiseman/openramble-voice-v5-gguf/resolve/69945daa93523cc4b9fef3c1ef3be64fad6e7467",
}
FILES = {
    "gigaam4": {
        "config.json": "90a6eaf3b2c8de5b64cd42cebd7b7816a0cec6d75cc175b6647b84b1a0649b7d",
        "v4_rnnt_e2e_vocab.txt": "4af4f59269ff664ea6a55838b12fa0cb5e07bd5e019202b4d38b3fbc9275e923",
        "v4_rnnt_encoder.int8.onnx": "b345ead5a2f072d9a1d7f0ced832048add976e6f7c135a27688d6db60221c0d8",
        "v4_rnnt_e2e_joint.int8.onnx": "b8a9206d22d64530a1ec8171f5a346da40da12f7af5d3a02d49c6fd0e4b19d03",
        "v4_rnnt_e2e_decoder.int8.onnx": "1009d19ffe876f8fd1d9cf1b40cf6c0b722d717191a4fa7f034a45050698bba2",
    },
    "openramble": {
        "openramble-voice-v5-Q8_0.gguf": "2e016d73aa546beb3577ef8787ddc6978ded961026af7a9e913e9f6b705d05ac",
    },
}


def download(provider: str) -> None:
    directory = Path(provider)
    directory.mkdir(exist_ok=True)
    for name, digest in FILES[provider].items():
        url = f"https://huggingface.co/{REVISIONS[provider]}/{name}"
        temp = directory / (name + ".part")
        cached = Path(__file__).parent / "weights" / provider / name
        if cached.is_file():
            shutil.copyfile(cached, temp)
        else:
            with urllib.request.urlopen(url, timeout=120) as source, temp.open("wb") as target:
                shutil.copyfileobj(source, target)
        with temp.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise RuntimeError(f"SHA-256 не совпадает для {name}")
        temp.replace(directory / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=REVISIONS)
    download(parser.parse_args().provider)
