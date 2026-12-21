"""Fetch only pinned CLIP weights and tokenizer. No model-supplied Python code."""

from pathlib import Path
import hashlib
import sys
import urllib.request

BASE = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/"
HASHES = {
    "onnx/vision_model_quantized.onnx": "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299",
    "onnx/text_model_quantized.onnx": "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a",
    "tokenizer.json": "bc1f77d20440541dd073ebae6f6c401087c7d34e",
}


def fetch(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for key, checksum in HASHES.items():
        dest = folder / Path(key).name
        if dest.exists():
            data = dest.read_bytes()
        else:
            with urllib.request.urlopen(BASE + key, timeout=90) as res:
                data = res.read(96000000)
        digest = (
            hashlib.sha256(data).hexdigest()
            if len(checksum) == 64
            else hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        )
        if digest != checksum:
            raise ValueError(f"{key} checksum mismatch")
        if not dest.exists():
            dest.write_bytes(data)
        print(key, digest)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]))
