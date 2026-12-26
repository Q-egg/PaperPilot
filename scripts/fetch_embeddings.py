"""Fetch just the tokenizer and quantized model. Verify pinned bytes before publishing."""
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import os
import shutil
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1] / ".models" / "e5"
FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "onnx/model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
}
SOURCES = [
    "https://modelscope.cn/models/Xenova/multilingual-e5-small/resolve/master/",
    "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/",
    "https://hf-mirror.com/Xenova/multilingual-e5-small/resolve/main/",
]


def checksum(path):
    h = sha256()
    with path.open("rb") as file:
        for part in iter(lambda: file.read(1024**2), b""):
            h.update(part)
    return h.hexdigest()


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = ROOT / Path(name).name
        if path.is_file() and checksum(path) == expected:
            continue
        for url in SOURCES:
            with NamedTemporaryFile(dir=ROOT, delete=False) as file:
                temp = Path(file.name)
            try:
                print("Fetching", url+name, flush=True)
                with urlopen(url+name, timeout=40) as response, temp.open("wb") as file:
                    shutil.copyfileobj(response, file)
                if checksum(temp) != expected:
                    raise ValueError("checksum mismatch")
                temp.chmod(0o644)
                os.replace(temp, path)
                print("Verified", path.name, flush=True)
                break
            except (OSError, ValueError) as exc:
                print("Failed", type(exc).__name__, flush=True)
            finally:
                temp.unlink(missing_ok=True)
        else:
            raise SystemExit("Unable to fetch verified E5 weights")


if __name__ == "__main__":
    main()
