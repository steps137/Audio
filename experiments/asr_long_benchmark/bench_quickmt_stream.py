"""Compare warmed QuickMT configurations on reconstructed Moonshine S/F events.

Run from the repository root. ASR release times come from archived TASK_004
traces replayed with the production stabilizer. The queue is a virtual single
worker whose service times are actual isolated calls. Qt and live ASR are absent.
"""

import argparse
from dataclasses import dataclass, field
from importlib.metadata import version
from itertools import product
import json
from pathlib import Path
from time import perf_counter, process_time

from bench_translation import ASSETS, VOICES, latency, write_json
from compare_stabilization import POLICIES, read_gzip, replay
from captions.quickmt import DEFAULT_MODEL, QuickMT
from captions.stabilizer import LineView
from captions.translation import plan_fragments


QUALITY_CASES = ('nastasia-01', 'nastasia-04', 'test-05', 'ref-14')
CONTINUATIONS = (('test-11', 'test-12'), ('test-15', 'test-16'), ('test-18', 'test-19'))
WARMUP = (
    'How does the service recover if the connection is lost?',
    'The request was declined.',
    'Only if the tests pass.',
    'The client can connect now.',
)


@dataclass
class Batch:
    """Ordered candidate submissions and obsolete fragment keys at an ASR release."""

    release_s: float
    removed: tuple
    jobs: list = field(default_factory=list)


def schedule(trace, policy):
    """Build deterministic batches using the production sentence planner and line views."""
    _, _, frames, _, _ = replay(trace, POLICIES[policy])
    if not frames:
        return []
    lines, previous, batches = {}, {}, []
    for frame in frames:
        for row in frame['lines']:
            fields = {name: value for name, value in row.items() if name != 'draft'}
            line = LineView(**fields)
            lines[line.line_id] = line
        append_batch(batches, previous, frame['wall_s'], lines.values())
    append_batch(batches, previous, trace['requests'][-1]['end_s'], lines.values(), finish=True)
    return batches


def append_batch(batches, previous, release_s, lines, *, finish=False):
    """Record source and finality changes for the virtual worker."""
    fragments = plan_fragments(tuple(lines), finish=finish)
    keys = {part.key for part in fragments}
    batch = Batch(release_s, tuple(key for key in previous if key not in keys))
    current = {}
    for part in fragments:
        final = part.closed and part.all_final
        current[part.key] = (part.english, final)
        if previous.get(part.key) != current[part.key]:
            batch.jobs.append({
                'key': part.key, 'source': part.english, 'final': final,
                'release_s': release_s,
            })
    previous.clear()
    previous.update(current)
    if batch.jobs or batch.removed:
        batches.append(batch)


def simulate(batches, measurements):
    """Dispatch at recorded release times, with latest-only pending work per key.

    Already running calls finish. Pending final jobs for unchanged fragments stay
    scheduled. Same-source promotion reuses its pending, active or completed call.
    Completion at the same timestamp as a release frees the worker after that batch.
    This estimates backlog and ready time only. It does not model UI acceptance.
    """
    waiting, completed = {}, {}
    active = None
    elapsed_s = 0.0
    rows = []
    highest_pending = 0

    def dispatch(limit):
        nonlocal active, elapsed_s
        while True:
            if active is not None:
                finish_s = active['finish_s']
                if finish_s > limit:
                    return
                elapsed_s = finish_s
                if active['status'] != 'invalidated':
                    completed[active['key']] = active
                active = None
            if not waiting or elapsed_s >= limit:
                return
            key = next(iter(waiting))
            active = waiting.pop(key)
            start_s = max(elapsed_s, active['release_s'])
            active.update(status='computed', start_s=start_s, finish_s=start_s + active['compute_s'])

    supplied = iter(measurements)
    for batch in batches:
        dispatch(batch.release_s)
        for key in batch.removed:
            obsolete = waiting.pop(key, None)
            if obsolete is not None:
                obsolete['status'] = 'removed'
            completed.pop(key, None)
            if active is not None and active['key'] == key:
                active['status'] = 'invalidated'
        for candidate in batch.jobs:
            row = dict(next(supplied))
            rows.append(row)
            key = candidate['key']
            running = active if active is not None and active['key'] == key and active['status'] != 'invalidated' else None
            prior = waiting.get(key) or running or completed.get(key)
            if prior is not None and prior['source'] == row['source']:
                prior['final'] = row['final']
                row['status'] = 'reused'
            else:
                if key in waiting:
                    waiting[key]['status'] = 'superseded'
                waiting[key] = row
        highest_pending = max(highest_pending, len(waiting))
        elapsed_s = batch.release_s
    dispatch(float('inf'))
    served = [row for row in rows if 'start_s' in row]
    return {
        'peak_pending_before_dispatch': highest_pending,
        'submitted': len(rows), 'computed': len(served),
        'computed_finals': sum(row['final'] for row in served),
        'superseded': sum(row['status'] == 'superseded' for row in rows),
        'removed': sum(row['status'] == 'removed' for row in rows),
        'reused': sum(row['status'] == 'reused' for row in rows),
        'invalidated_in_flight': sum(row['status'] == 'invalidated' for row in rows),
        'wait': latency([row['start_s'] - row['release_s'] for row in served]),
        'ready': latency([row['finish_s'] - row['release_s'] for row in served]),
        'rows': rows,
    }


def quality_inputs(path):
    """Read exact TASK_005 control text and add joined/split forms for comparison."""
    data = json.loads(path.read_text(encoding='utf-8'))
    rows = {row['id']: row for row in data['rows']}
    cases = []
    for key in QUALITY_CASES:
        row = rows[key]
        cases.append({'id': key, 'parts': [row['text']], 'historical': row['translation']})
        if row['kind'] == 'archive':
            line = LineView(1, 0, row['text'], '', True)
            parts = plan_fragments((line,), finish=True)
            cases.append({'id': f'{key}-sentences', 'parts': [part.english for part in parts]})
    for keys in CONTINUATIONS:
        parts = [rows[key]['text'] for key in keys]
        name = '+'.join(keys)
        cases.extend(({'id': name, 'parts': parts}, {'id': f'{name}-joined', 'parts': [' '.join(parts)]}))
    return cases


def measure(engine, batches):
    """Time every candidate regardless of whether the virtual queue would drop it."""
    rows, lengths = [], {'1–10': [], '11–30': [], '31+': []}
    for batch in batches:
        for job in batch.jobs:
            start = perf_counter()
            translation = engine.translate(job['source'])
            elapsed_s = perf_counter() - start
            size = len(job['source'].split())
            bucket = '1–10' if size <= 10 else '11–30' if size <= 30 else '31+'
            lengths[bucket].append(elapsed_s)
            rows.append(dict(job, compute_s=elapsed_s, russian=translation))
    result = simulate(batches, rows)
    result['compute_by_words'] = {key: latency(values) for key, values in lengths.items()}
    result['compute'] = latency([row['compute_s'] for row in rows])
    return result


def run_configuration(args, corpus, cases, threads, beam):
    """Construct an independent model, then measure the same corpus and quality cases."""
    import psutil

    process = psutil.Process()
    started = perf_counter()
    engine = QuickMT(args.model, threads, beam)
    load_s = perf_counter() - started
    started = perf_counter()
    for source in WARMUP:
        engine.translate(source)
    warmup_s = perf_counter() - started
    start_rss = peak_rss = process.memory_info().rss
    cpu_start, wall_start = process_time(), perf_counter()
    streams = {}
    for name, batches in corpus.items():
        streams[name] = measure(engine, batches)
        peak_rss = max(peak_rss, process.memory_info().rss)
    wall_s, cpu_s = perf_counter() - wall_start, process_time() - cpu_start
    quality = [dict(case, russian=[engine.translate(part) for part in case['parts']]) for case in cases]
    return {
        'threads': threads, 'beam_size': beam, 'compute_type': engine.compute_type,
        'load_s': load_s, 'warmup_s': warmup_s, 'archive_wall_s': wall_s, 'archive_cpu_s': cpu_s,
        'rss_after_warmup_bytes': start_rss, 'rss_sampled_max_bytes': peak_rss,
        'streams': streams, 'quality': quality,
    }


def main():
    """Replay the same deterministic archive schedule for each requested configuration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, default=DEFAULT_MODEL)
    parser.add_argument('--trace-dir', type=Path, default=ASSETS / 'moonshine_latency/full')
    parser.add_argument('--cases', type=Path, default=ASSETS / 'local_translation_models/quickmt.json')
    parser.add_argument('--voices', nargs='+', choices=VOICES, default=VOICES)
    parser.add_argument('--threads', nargs='+', type=int, choices=(1, 2, 4), default=(1, 2, 4))
    parser.add_argument('--beams', nargs='+', type=int, choices=(1, 2), default=(1, 2))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    traces = {voice: args.trace_dir / f'medium.a.{voice}.r1.json.gz' for voice in args.voices}
    corpus = {}
    for voice, path in traces.items():
        trace = read_gzip(path)
        for policy in ('2x3-timer', 'final'):
            corpus[f'{voice}/{policy}'] = schedule(trace, policy)
    cases = quality_inputs(args.cases)
    results = []
    for threads, beam in product(args.threads, args.beams):
        result = run_configuration(args, corpus, cases, threads, beam)
        results.append(result)
        print(f'threads={threads} beam={beam} archive={result["archive_wall_s"]:.1f}s', flush=True)
    write_json(args.output, {
        'stage': 'archive_replay_with_virtual_queue',
        'note': 'ASR return/timer releases plus measured translation times. No live ASR or paint times.',
        'model': str(args.model), 'ctranslate2': version('ctranslate2'), 'sentencepiece': version('sentencepiece'),
        'traces': {voice: str(path) for voice, path in traces.items()}, 'cases': str(args.cases),
        'configurations': results,
    })


if __name__ == '__main__':
    main()
