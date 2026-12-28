"""Verify the two ElevenLabs voices and save same-take PCM and alignment."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
import wave


HOST = "api.elevenlabs.io"
MODEL = "eleven_multilingual_v2"
RATE = 24000
NASTASIA_ID = "UrqGMRmIdd73BHEhBvt6"


class SameHostRedirect(HTTPRedirectHandler):
    """Keep the credential on the official HTTPS API host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        address = urlsplit(newurl)
        if address.scheme != "https" or address.netloc != HOST:
            raise RuntimeError("ElevenLabs redirected outside its HTTPS API host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def api(path, key, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(f"https://{HOST}{path}", data=body,
                      headers={"xi-api-key": key, "Content-Type": "application/json"})
    try:
        with build_opener(SameHostRedirect()).open(request, timeout=210) as response:
            return json.load(response)
    except HTTPError as error:
        method = "POST" if payload is not None else "GET"
        raise RuntimeError(f"ElevenLabs {method} {path} returned HTTP {error.code}") from None


def verify_voices(key, voices):
    """Require both exact account voices to be visible before any synthesis call."""
    for _, expected, voice_id in voices:
        voice = api(f"/v1/voices/{voice_id}", key)
        actual = " ".join(voice.get("name", "").replace("–", "-").replace("—", "-").split())
        expected_names = {expected.casefold()}
        if voice_id == NASTASIA_ID:
            expected_names.add("ai.nastasia")
        if voice.get("voice_id") != voice_id or actual.casefold() not in expected_names:
            raise RuntimeError(f"Voice {voice_id} is visible as {actual!r}, expected {expected!r}")
        print(f"Verified {actual} ({voice_id})", flush=True)


def sentence_spans(sentences, alignment):
    """Map exact character alignment to first and last lexical character times."""
    required = {"characters", "character_start_times_seconds", "character_end_times_seconds"}
    if not isinstance(alignment, dict) or not required.issubset(alignment):
        return []
    actual = "".join(alignment["characters"])
    starts = alignment["character_start_times_seconds"]
    ends = alignment["character_end_times_seconds"]
    if actual != " ".join(sentences) or len(starts) != len(actual) or len(ends) != len(actual):
        return []
    offset = 0
    spans = []
    for i, sentence in enumerate(sentences, 1):
        tokens = list(re.finditer(r"\w", sentence))
        if not tokens:
            return []
        spans.append({"id": i, "start_s": starts[offset + tokens[0].start()],
                      "end_s": ends[offset + tokens[-1].end() - 1]})
        offset += len(sentence) + 1
    return spans


def synthesize(key, voice, sentences, output):
    """Submit one request and keep its exact raw character alignment with the WAV."""
    name, display, voice_id = voice
    text = " ".join(sentences)
    text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    wav = output / f"{name}.wav"
    timing = output / f"{name}.timing.json"
    raw = output / f"{name}.elevenlabs_alignment.json"
    if wav.is_file() and timing.is_file() and raw.is_file():
        saved = json.loads(timing.read_text(encoding="utf-8"))
        if saved.get("reference_sha256") == text_hash and saved.get("voice_id") == voice_id:
            print(f"Using existing same-text take for {display}", flush=True)
            return
    if any(path.exists() for path in (wav, timing, raw)):
        raise FileExistsError(f"Existing or partial take for {display}; choose a new output directory")

    response = api(f"/v1/text-to-speech/{voice_id}/with-timestamps?output_format=pcm_24000",
                   key, {"text": text, "model_id": MODEL})
    audio = base64.b64decode(response["audio_base64"], validate=True)
    if not audio or len(audio) % 2 or audio.startswith(b"RIFF"):
        raise ValueError("Expected raw mono 16-bit PCM from ElevenLabs")
    alignment = response.get("alignment")
    spans = sentence_spans(sentences, alignment)
    wav_stage = wav.with_suffix(".staged.wav")
    with wave.open(str(wav_stage), "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        file.writeframes(audio)
    raw.write_text(json.dumps({"alignment": alignment, "normalized_alignment": response.get("normalized_alignment")},
                              ensure_ascii=False) + "\n", encoding="utf-8")
    timing.write_text(json.dumps({"voice": display, "voice_id": voice_id, "model": MODEL,
                                  "reference_sha256": text_hash,
                                  "time_source": "ElevenLabs character alignment" if spans else None,
                                  "sentences": spans}, indent=2) + "\n", encoding="utf-8")
    wav_stage.replace(wav)
    print(f"Saved {display}: {len(audio) / (RATE * 2):.2f} s; aligned sentences: {len(spans)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ernesto-id", default=os.getenv("ELEVENLABS_ERNESTO_VOICE_ID", ""))
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    key = os.getenv("ELEVENLABS_API_KEY", "")
    if not key:
        parser.error("Set ELEVENLABS_API_KEY in the process environment or secret store")
    if not re.fullmatch(r"[a-zA-Z0-9]{12,64}", args.ernesto_id):
        parser.error("Pass the Ernesto voice ID copied from My Voices using --ernesto-id or ELEVENLABS_ERNESTO_VOICE_ID")
    if not args.preflight and (args.reference is None or args.output is None):
        parser.error("Generation needs --reference and --output")
    voices = [("nastasia", "Nastasia", NASTASIA_ID), ("ernesto", "Ernesto - Mexican-American Accent", args.ernesto_id)]
    verify_voices(key, voices)
    if args.preflight:
        return

    sentences = [line.strip() for line in args.reference.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(" ".join(sentences).split()) <= 500:
        parser.error("The benchmark reference must exceed 500 words")
    args.output.mkdir(parents=True, exist_ok=True)
    for voice in voices:
        synthesize(key, voice, sentences, args.output)


if __name__ == "__main__":
    main()
