"""Compare single-fragment CPU translations on shared synthetic inputs and ASR traces."""

import argparse
import gzip
from importlib.metadata import version
import json
from pathlib import Path
import platform
import socket
from statistics import quantiles
import subprocess
import sys
from time import perf_counter, process_time, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from captions.quickmt import MAX_OUTPUT, QuickMT


ASSETS = Path("docs/reports/assets")
VOICES = ("nastasia", "ernesto", "english_us", "english_indian_accent")
BEAM_SIZE = 2
CONTROL = (
    ("negation", "We never retry a declined payment, even if the request times out."),
    ("negation", "The deployment did not fail because of the cache. It failed because the worker never started."),
    ("condition", "Ship the migration only if the rollback test passes and the on-call engineer approves."),
    ("condition", "Can we keep serving read requests unless both replicas go offline?"),
    ("number", "The fee was $0.15 per request, not $15 per customer."),
    ("number", "The p95 latency rose from 80 to 180 milliseconds, while the median stayed below 50 milliseconds."),
    ("deadline", "We can send the draft by Thursday, but we cannot release it before next Tuesday."),
    ("actor", "The client drops the connection before the proxy can forward the response."),
    ("terminology", "How would you prevent a second charge when the first response was lost and the same idempotency key is reused?"),
    ("idiom", "The team kicked the can down the road until the next on-call rotation."),
    ("fragment", "We can deploy on Friday"),
    ("fragment", "only if the rollback test passes"),
    ("fragment", "Do not expose the endpoint unless"),
    ("fragment", "the token has been revoked"),
    ("fragment", "Twenty-seven thousand four hundred and"),
    ("fragment", "fifty milliseconds after the second retry"),
    ("fragment", "Could you walk me through why"),
    ("fragment", "in an application called Mira, which is"),
    ("fragment", "One app where all these agents work together."),
)


def read_gzip(path):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        return json.load(source)


def fresh_confirmations(events, seen):
    """Yield first completed lines in callback order, sealing even blank confirmations."""
    for event in events:
        uid = event["line_id"]
        if not event["complete"] or uid in seen:
            continue
        seen.add(uid)
        if event["text"].strip():
            yield event


def archive_blocks(trace, voice):
    """Reconstruct app publication after each response, including the final flush."""
    requests = trace["requests"]
    final = [dict(line, complete=True, request=len(requests) - 1) for line in trace["final"]]
    for index, event in enumerate(fresh_confirmations(trace["events"] + final, set()), 1):
        request = requests[event["request"]]
        yield {"id": f"{voice}-{index:02}", "kind": "archive", "voice": voice,
               "line_id": event["line_id"], "release_s": request["end_s"],
               "audio_s": request["audio_end_s"], "text": event["text"].strip()}


def corpus():
    """Yield one input per request, with no cross-request text or model-specific edits."""
    reference = (ASSETS / "asr_long_benchmark/reference.txt").read_text(encoding="utf-8")
    sentences = [line for line in reference.splitlines() if line.strip()]
    if len(sentences) != 33:
        raise ValueError(f"Expected 33 reference sentences, found {len(sentences)}")
    for index, sentence in enumerate(sentences, 1):
        yield {"id": f"ref-{index:02}", "kind": "reference", "text": sentence}
    for index, (focus, sentence) in enumerate(CONTROL, 1):
        yield {"id": f"test-{index:02}", "kind": "control", "focus": focus, "text": sentence}
    for voice in VOICES:
        path = ASSETS / "moonshine_latency/full" / f"medium.a.{voice}.r1.json.gz"
        yield from archive_blocks(read_gzip(path), voice)


class CTranslate:
    """Load a local CTranslate2 checkpoint and preserve its source/target tokenization."""

    def __init__(self, kind, root, threads):
        self.kind = kind
        source = root / kind
        self.identity = json.loads((source / "benchmark-source.json").read_text(encoding="utf-8"))
        if kind == "quickmt":
            self.engine = QuickMT(source, threads, BEAM_SIZE)
        else:
            self._load_converted(kind, root, source, threads)
        self.config = dict(self.identity, runtime=f"CTranslate2 {version('ctranslate2')}",
                           tokenizer=f"SentencePiece {version('sentencepiece')}", threads=threads,
                           compute_type=self.engine.compute_type, beam_size=BEAM_SIZE, max_output=MAX_OUTPUT)

    def _load_converted(self, kind, root, source, threads):
        """Load a converted OPUS or NLLB engine and the original tokenizer files."""
        import ctranslate2
        import sentencepiece

        self.engine = ctranslate2.Translator(str(root / f"{kind}-int8"),
                                            device="cpu", compute_type="int8",
                                            intra_threads=threads, inter_threads=1)
        sp_files = {"opus": ("source.spm", "target.spm"),
                    "nllb": ("sentencepiece.bpe.model", "sentencepiece.bpe.model")}
        source_name, target_name = sp_files[kind]
        self.source_sp = sentencepiece.SentencePieceProcessor(model_file=str(source / source_name))
        self.target_sp = sentencepiece.SentencePieceProcessor(model_file=str(source / target_name))

    def translate(self, source):
        if self.kind == "quickmt":
            return self.engine.translate(source)
        tokens = self.source_sp.encode(source, out_type=str)
        options = {}
        if self.kind == "opus":
            tokens.append("</s>")
        if self.kind == "nllb":
            tokens = ["eng_Latn", *tokens, "</s>"]
            options["target_prefix"] = [["rus_Cyrl"]]
        result = self.engine.translate_batch([tokens], beam_size=BEAM_SIZE,
                                             max_decoding_length=MAX_OUTPUT, **options)[0]
        target = result.hypotheses[0]
        if self.kind == "nllb" and target and target[0] == "rus_Cyrl":
            target = target[1:]
        return self.target_sp.decode(target)


class LlamaServer:
    """Send translation-only requests directly to the already running local server."""

    def __init__(self, root, port, threads):
        source = root / "hymt"
        identity = json.loads((source / "benchmark-source.json").read_text(encoding="utf-8"))
        self.url = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}))
        with self.opener.open(self.url + "/props", timeout=5) as response:
            props = json.load(response)
        self.config = dict(identity, runtime="llama.cpp server", threads=threads,
                           gguf=Path(props["model_path"]).name, compute_type="Q4_K_M weights",
                           temperature=0, max_output=MAX_OUTPUT)

    def translate(self, source):
        instruction = "Translate the following segment into Russian, without additional explanation."
        body = {"messages": [{"role": "user", "content": f"{instruction}\n\n{source}"}],
                "temperature": 0.0, "max_tokens": MAX_OUTPUT, "cache_prompt": False}
        request = Request(self.url + "/v1/chat/completions", json.dumps(body).encode("utf-8"),
                          {"Content-Type": "application/json"})
        with self.opener.open(request, timeout=60) as response:
            choice = json.load(response)["choices"][0]
        if choice["finish_reason"] == "length":
            raise RuntimeError("Hy-MT response reached the translation token limit")
        return choice["message"]["content"].strip()


def load_model(kind, root, threads, port):
    if kind == "hymt":
        return LlamaServer(root, port, threads)
    return CTranslate(kind, root, threads)


def latency(values):
    """Convert duration samples in seconds to millisecond summary statistics."""
    if len(values) < 2:
        return {"n": len(values), **({"ms": 1000 * values[0]} if values else {})}
    pct = quantiles(values, n=100, method="inclusive")
    return {"n": len(values), "p50_ms": 1000 * pct[49], "p95_ms": 1000 * pct[94],
            "max_ms": 1000 * max(values)}


def run(args):
    """Measure warm single-call time and reconstruct a FIFO schedule per voice."""
    import psutil

    process = psutil.Process()
    server = psutil.Process(args.server_pid) if getattr(args, "server_pid", None) else None
    started = perf_counter()
    model = load_model(args.model, args.models, args.threads, args.port)
    load_s = perf_counter() - started
    warmup = "How does the service recover if the connection is lost?"
    started = perf_counter()
    model.translate(warmup)
    first_s = perf_counter() - started
    for source in ("The request was declined.", "Only if the tests pass.", "The client can connect now."):
        model.translate(source)
    rows = []
    previous_finish = {}
    max_rss = process.memory_info().rss
    server_rss = server.memory_info().rss if server else None
    cpu_start, wall_start = process_time(), perf_counter()
    for item in corpus():
        started = perf_counter()
        translated = model.translate(item["text"])
        elapsed = perf_counter() - started
        row = dict(item, translation=translated, compute_s=elapsed)
        if "release_s" in item:
            release = item["release_s"]
            begin = max(release, previous_finish.get(item["voice"], release))
            previous_finish[item["voice"]] = begin + elapsed
            row.update(wait_s=begin - release, ready_s=begin + elapsed - release)
        max_rss = max(max_rss, process.memory_info().rss)
        if server:
            server_rss = max(server_rss, server.memory_info().rss)
        rows.append(row)
    cpu_s = process_time() - cpu_start
    wall_s = perf_counter() - wall_start
    recorded = [row for row in rows if row["kind"] == "archive"]
    lengths = {"short_1_10": [], "medium_11_30": [], "long_31_plus": []}
    for row in recorded:
        word_count = len(row["text"].split())
        bucket = "short_1_10" if word_count <= 10 else "medium_11_30" if word_count <= 30 else "long_31_plus"
        lengths[bucket].append(row["compute_s"])
    result = {"model": args.model, "configuration": model.config, "platform": platform.platform(),
              "load_s": load_s, "first_s": first_s, "rows": rows,
              "archive_compute": latency([row["compute_s"] for row in recorded]),
              "archive_lengths": {key: latency(times) for key, times in lengths.items()},
              "archive_fifo_wait": latency([row["wait_s"] for row in recorded]),
              "archive_fifo_ready": latency([row["ready_s"] for row in recorded]),
              "python_peak_rss_bytes": max_rss, "python_cpu_s": cpu_s, "wall_s": wall_s,
              "server_start_s": getattr(args, "server_start_s", None), "server_peak_rss_bytes": server_rss}
    write_json(args.output, result)
    print(args.model, json.dumps(result["archive_compute"]), flush=True)


def write_json(output, data):
    """Keep the old evidence intact until a complete new payload is serialized."""
    output.parent.mkdir(parents=True, exist_ok=True)
    pending = output.with_suffix(output.suffix + ".incomplete")
    pending.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(output)


def run_managed_server(args):
    """Run one pinned GGUF server on loopback and close only the process we started."""
    gguf, = sorted((args.models / "hymt").glob("*.gguf"))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        args.port = probe.getsockname()[1]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    log_path = args.output.with_suffix(".server.log")
    flags = [str(args.server.resolve()), "-m", str(gguf.resolve()), "--host", "127.0.0.1",
             "--port", str(args.port), "-t", str(args.threads), "-tb", str(args.threads),
             "-ngl", "0", "-c", "1024", "-np", "1", "--no-webui"]
    with log_path.open("wb") as log:
        started = perf_counter()
        server = subprocess.Popen(flags, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            client = build_opener(ProxyHandler({}))
            while perf_counter() - started < 45 and server.poll() is None:
                try:
                    with client.open(f"http://127.0.0.1:{args.port}/health", timeout=1) as response:
                        if json.load(response)["status"] == "ok":
                            break
                except (OSError, URLError):
                    sleep(0.25)
            else:
                raise RuntimeError(f"llama-server failed to become ready; see {log_path}")
            args.server_start_s = perf_counter() - started
            args.server_pid = server.pid
            run(args)
        finally:
            server.terminate()
            server.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("quickmt", "opus", "nllb", "hymt"))
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--port", type=int, default=18085)
    parser.add_argument("--server", type=Path, help="Path of the pinned llama-server executable for Hy-MT")
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    if args.model == "hymt" and args.server:
        run_managed_server(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
