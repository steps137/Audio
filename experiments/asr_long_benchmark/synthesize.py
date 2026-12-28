"""Render the known OmniVoice designs and retain reference sentence times."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import soundfile as sf
import torch
from omnivoice import OmniVoice


VOICES = {"english_us": "male, american accent", "english_indian_accent": "male, indian accent"}
SEED = 721
STEPS = 24
PAUSE_S = 0.17


def speech_extent(audio, rate):
    """Estimate onset and offset with a relative RMS threshold over 10 ms."""
    width = round(rate * 0.01)
    padding = (-len(audio)) % width
    frames = np.pad(audio, (0, padding)).reshape(-1, width)
    envelope = np.sqrt(np.mean(frames * frames, axis=1))
    active = np.flatnonzero(envelope > envelope.max() * 0.024)
    if not len(active):
        raise ValueError("OmniVoice returned a silent sentence")
    return int(active[0]) * width, min(len(audio), (int(active[-1]) + 1) * width)


def synthesize(model, voice, sentences, output_dir, scratch):
    """Synthesize one sentence at a time and reuse completed, matching parts."""
    signature = [voice, VOICES[voice], SEED, STEPS, sentences]
    key = hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:16]
    parts = scratch / f"{voice}-{key}"
    parts.mkdir(parents=True, exist_ok=True)
    rate = model.sampling_rate
    pause = np.zeros(round(rate * PAUSE_S), dtype=np.float32)
    sections = []
    spans = []
    cursor = 0
    for index, sentence in enumerate(sentences, start=1):
        part = parts / f"{index:03d}.wav"
        if part.exists():
            audio, part_rate = sf.read(part, dtype="float32")
            if part_rate != rate:
                raise ValueError(f"Unexpected sample rate in {part}")
        else:
            start_time = perf_counter()
            torch.manual_seed(SEED + index)
            audio = model.generate(text=sentence, language="en", instruct=VOICES[voice], num_step=STEPS)[0]
            pending = part.with_suffix(".new.wav")
            sf.write(pending, audio, rate, subtype="PCM_16")
            pending.replace(part)
            audio, _ = sf.read(part, dtype="float32")
            print(f"{voice} {index}/{len(sentences)} | {len(audio) / rate:.2f} s speech | "
                  f"{perf_counter() - start_time:.1f} s wall", flush=True)

        onset, offset = speech_extent(audio, rate)
        spans.append({"id": index, "start_s": (cursor + onset) / rate, "end_s": (cursor + offset) / rate})
        cursor += len(audio) + len(pause)
        sections.extend((audio, pause))

    waveform = np.concatenate(sections)
    sf.write(output_dir / f"{voice}.wav", waveform, rate, subtype="PCM_16")
    metadata = {"voice": voice, "design": VOICES[voice], "time_source": "sentence RMS envelope",
                "steps": STEPS, "seed_base": SEED, "extra_pause_s": PAUSE_S, "sentences": spans}
    (output_dir / f"{voice}.timing.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {voice} | {len(waveform) / rate:.2f} s", flush=True)


def main():
    """Load local OmniVoice weights, quantize in memory and render the fixture pair."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--voice", action="append", choices=VOICES)
    args = parser.parse_args()

    sentences = [line.strip() for line in args.reference.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(" ".join(sentences).split()) <= 500:
        parser.error("The benchmark reference must exceed 500 words")
    args.output.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(8)
    model = OmniVoice.from_pretrained(str(args.weights), device_map="cpu", dtype=torch.float32)
    torch.ao.quantization.quantize_dynamic(model.llm, {torch.nn.Linear}, dtype=torch.qint8, inplace=True)
    for voice in args.voice or VOICES:
        synthesize(model, voice, sentences, args.output, args.scratch)


if __name__ == "__main__":
    main()
