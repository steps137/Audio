"""Install the two named Sherpa-ONNX model archives into an explicit model root."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
from urllib.request import Request, urlopen


RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
PACKAGES = {
    "nemotron": "sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25",
    "qwen": "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25",
}


def install(package, models, cache):
    """Download the pinned release and extract regular members into a new directory."""
    url = RELEASE + package + ".tar.bz2"
    target = models / package
    receipt = target / "release-source.json"
    if receipt.is_file():
        print(f"Already installed: {target}", flush=True)
        return
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Existing incomplete model directory: {target}")

    archive = cache / f"{package}.tar.bz2"
    if not archive.is_file():
        pending = archive.with_suffix(".download")
        print(f"Downloading {package}", flush=True)
        with urlopen(Request(url, headers={"User-Agent": "Audio ASR benchmark"}), timeout=100) as response:
            with pending.open("wb") as destination:
                shutil.copyfileobj(response, destination, length=2**20)
        pending.replace(archive)

    target.mkdir(exist_ok=False)
    seen = set()
    print(f"Extracting {archive.stat().st_size:,} bytes to {target}", flush=True)
    with tarfile.open(archive, mode="r|bz2") as source:
        for member in source:
            parts = PurePosixPath(member.name).parts
            key = "/".join(parts).casefold()
            if (not parts or parts[0] != package or key in seen
                    or any(part in {"..", "."} or ":" in part or "\\" in part for part in parts)
                    or not (member.isdir() or member.isreg())):
                raise ValueError(f"Unsafe or unexpected member: {member.name}")
            seen.add(key)
            path = models.joinpath(*parts)
            if not path.resolve().is_relative_to(target):
                raise ValueError(f"Archive member leaves the intended destination: {member.name}")
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst, length=2**20)

    with archive.open("rb") as content:
        checksum = hashlib.file_digest(content, "sha256").hexdigest()
    receipt.write_text(json.dumps({"url": url, "archive_sha256": checksum}, indent=2) + "\n", encoding="utf-8")
    print(f"Installed {target} | SHA-256 {checksum}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("package", choices=PACKAGES, nargs="+")
    args = parser.parse_args()
    models = args.models.resolve(strict=True)
    if models != args.models.absolute():
        parser.error("The model root must be a real, explicit directory")
    args.cache.mkdir(parents=True, exist_ok=True)
    for model in args.package:
        install(PACKAGES[model], models, args.cache)


if __name__ == "__main__":
    main()
