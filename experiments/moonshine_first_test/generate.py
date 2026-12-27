"""Generate the same interview excerpt with two local OmniVoice prompts."""

import argparse
import os
from pathlib import Path
from time import perf_counter

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import soundfile as sf
import torch
from omnivoice import OmniVoice


SEED = 721
DEFAULT_STEPS = 24


def synthesize(model, paragraphs, style, name, output_dir, steps):
    """Render one accent consistently by reusing one voice design and random seed."""
    torch.manual_seed(SEED)
    sections = []
    for index, paragraph in enumerate(paragraphs, start=1):
        started = perf_counter()
        section = model.generate(
            text=paragraph, language="en", instruct=style, num_step=steps,
            audio_chunk_duration=8.0, audio_chunk_threshold=12.0,
        )[0]
        sections.append(section)
        print(f"{name} {index}/{len(paragraphs)}: {len(section) / model.sampling_rate:.2f} s audio in "
              f"{perf_counter() - started:.1f} s", flush=True)

    waveform = np.concatenate(sections)
    destination = output_dir / f"{name}.wav"
    sf.write(destination, waveform, model.sampling_rate, subtype="PCM_16")
    print(f"Saved {destination}: {len(waveform) / model.sampling_rate:.2f} s", flush=True)


def main():
    """Load only installed weights and write the specified experimental files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS)
    parser.add_argument("--int8", action="store_true", help="Quantize CPU transformer linear layers in memory")
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("--steps must be positive")

    paragraphs = args.reference.read_text(encoding="utf-8").strip().split("\n\n")
    args.output.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(6)
    print("Loading local OmniVoice on CPU", flush=True)
    model = OmniVoice.from_pretrained(str(args.weights), device_map="cpu", dtype=torch.float32)
    if args.int8:
        print(f"Quantizing transformer with {torch.backends.quantized.engine}", flush=True)
        torch.ao.quantization.quantize_dynamic(model.llm, {torch.nn.Linear}, dtype=torch.qint8, inplace=True)
    synthesize(model, paragraphs, "male, american accent", "english_us", args.output, args.steps)
    synthesize(model, paragraphs, "male, indian accent", "english_indian_accent", args.output, args.steps)


if __name__ == "__main__":
    main()
