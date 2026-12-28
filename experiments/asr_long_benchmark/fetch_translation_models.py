"""Download only the published files used by the TASK_005 CPU benchmark."""

import argparse
import json
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download


MODELS = {
    "quickmt": ("quickmt/quickmt-en-ru", ("config.json", "model.bin", "*.spm.model", "*_vocabulary.json")),
    "opus": ("Helsinki-NLP/opus-mt-en-ru", ("*.json", "*.spm", "pytorch_model.bin")),
    "nllb": ("facebook/nllb-200-distilled-600M", ("*.json", "sentencepiece.bpe.model", "pytorch_model.bin")),
    "hymt": ("tencent/Hy-MT3-1.8B-GGUF", ("*[Qq]4_[Kk]_[Mm].gguf",)),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("model", choices=MODELS)
    parser.add_argument("--revision", help="Exact Hub commit from a previous run")
    args = parser.parse_args()

    repo, patterns = MODELS[args.model]
    folder = args.root / args.model
    manifest = folder / "benchmark-source.json"
    if manifest.exists():
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        if args.revision and saved["revision"] != args.revision:
            parser.error(f"{folder} already contains a different revision")
        args.revision = saved["revision"]

    api = HfApi()
    info = api.model_info(repo, revision=args.revision, token=False)
    print(f"Downloading {repo} at {info.sha} to {folder}", flush=True)
    snapshot_download(repo, revision=info.sha, local_dir=folder, allow_patterns=patterns,
                      token=False, max_workers=4)
    manifest.write_text(json.dumps({"repo": repo, "revision": info.sha}, indent=2) + "\n",
                        encoding="utf-8")


if __name__ == "__main__":
    main()
