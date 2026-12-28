"""Assemble stable ASR text into translation requests and match async replies."""

from dataclasses import dataclass
import re
from threading import Condition, Thread
from time import perf_counter_ns

from .stabilizer import LineView


_TERMINAL = re.compile(r'''[.!?]+["'”’\])]*(?=\s|$)''')
_ABBREVIATION = re.compile(
    r"\b(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|approx|fig|no|dept|inc|ltd|e\.g|i\.e)\.$"
    r"|\b(?:[A-Za-z]\.){2,}$", re.IGNORECASE,
)
_INITIAL = re.compile(r"\b[A-Z]\.$")
_OPEN_END = re.compile(
    r"\b(?:which is|which are|that is|as long as|such as|and|or|because|if|the|a|an|to|of|for|with|in|from|at|by)$",
    re.IGNORECASE,
)
_CONTINUATION = re.compile(
    r"^(?:only if|unless|provided that|because|which|where|and|or|but|when|until|so that|than)\b",
    re.IGNORECASE,
)
_BROKEN_NUMBER = re.compile(r"\d[.,]$")


@dataclass(frozen=True)
class Fragment:
    """Input and source character ranges in ASR order. Ends are exclusive."""

    english: str
    spans: tuple[tuple[int, int, int], ...]
    closed: bool
    all_final: bool
    paragraph_offsets: tuple[int, ...]

    @property
    def key(self):
        line, start, _ = self.spans[0]
        return line, start


@dataclass(frozen=True)
class CaptionBlock:
    """One upper-pane pair and the current status of its Russian text.

    The source map links each line and character range to its paragraph offset.
    Offsets count Python characters, including characters outside the BMP.
    """

    key: tuple[int, int]
    english: str
    russian: str | None
    state: str
    source_map: tuple[tuple[int, int, int, int], ...] = ()


@dataclass(frozen=True)
class TranslationRequest:
    """An immutable snapshot, using process-monotonic time in nanoseconds."""

    epoch: int
    key: tuple[int, int]
    version: int
    english: str
    queued_ns: int


@dataclass(frozen=True)
class TranslationResult:
    """Worker result. Warmup errors have no associated text request."""

    epoch: int
    request: TranslationRequest | None
    started_ns: int
    finished_ns: int
    russian: str | None = None
    error: str = ''

    @property
    def queued_ns(self):
        return self.request.queued_ns if self.request is not None else self.started_ns


def _ends_sentence(text, match):
    if match.group().startswith('.'):
        stem = text[:match.start() + 1]
        if match.group().startswith('...'):
            return True
        if _ABBREVIATION.search(stem) or (_INITIAL.search(stem) and match.end() < len(text)):
            return False
    return True


def _join_between(previous, following):
    """Return a joiner for adjacent source lines, or None for a new block."""
    if _BROKEN_NUMBER.search(previous) and following[0].isdecimal():
        return ''
    match = next((end for end in _TERMINAL.finditer(previous) if end.end() == len(previous)), None)
    if match is not None:
        return None if _ends_sentence(previous, match) and not _INITIAL.search(previous) else ' '
    if (_OPEN_END.search(previous) or previous.endswith((',', ':', '—', '-'))
            or _CONTINUATION.match(following)):
        return ' '
    return None


def _group_fragments(text, ranges, boundary):
    """Map each sentence back to source ranges, including cross-line inputs."""
    start = 0
    endings = [(match.end(), True) for match in _TERMINAL.finditer(text) if _ends_sentence(text, match)]
    if endings and endings[-1][0] == len(text) and _BROKEN_NUMBER.search(text):
        # A following ASR row can carry the fractional digits. Delay sealing
        # this boundary while the first Russian result is already visible.
        endings[-1] = (len(text), boundary)
    if not endings or endings[-1][0] < len(text):
        endings.append((len(text), boundary))
    for end, ended in endings:
        while start < end and text[start].isspace():
            start += 1
        if start == end:
            continue
        spans = []
        offsets = []
        all_final = True
        for left, right, source_start, row in ranges:
            low, high = max(left, start), min(right, end)
            if low < high:
                spans.append((row.line_id, source_start + low - left, source_start + high - left))
                offsets.append(low - start)
                all_final = all_final and row.final
        yield Fragment(text[start:end], tuple(spans), ended and all_final, all_final, tuple(offsets))
        start = end


def _plan_fragments(lines, consumed, finish):
    """Only the unresolved suffix enters this pass during a live session."""
    text = ''
    ranges = []
    for row in sorted(lines, key=lambda line: (line.start_s, line.line_id)):
        offset = consumed.get(row.line_id, 0)
        portion = row.top[offset:]
        stripped = portion.strip()
        if not stripped:
            continue
        offset += len(portion) - len(portion.lstrip())
        joiner = _join_between(text, stripped) if text else ''
        if joiner is None:
            # A boundary inferred using preliminary speech is still reversible.
            yield from _group_fragments(text, ranges, row.final)
            text, ranges = '', []
            joiner = ''
        left = len(text) + len(joiner)
        text = text + joiner + stripped
        ranges.append((left, len(text), offset, row))
    yield from _group_fragments(text, ranges, finish)


def plan_fragments(lines, *, finish=False):
    """Project a snapshot of upper ASR rows, without queue or history state."""
    return tuple(_plan_fragments(lines, {}, finish))


def _is_prefix(older, newer):
    """Compare full source words. A digit appended to a number is a correction."""
    return older == newer or newer.startswith(older + ' ')


@dataclass
class _Entry:
    fragment: Fragment
    version: int
    valid_since: int
    russian: str | None = None
    translated_text: str = ''
    translated_version: int = -1
    invalidated: bool = False

    def block(self, error):
        fragment = self.fragment
        if self.russian is None:
            state = 'error' if error else 'updating' if self.invalidated else 'waiting'
        else:
            state = 'ready' if fragment.closed and self.translated_text == fragment.english else 'preview'
        source_map = tuple((*span, offset) for span, offset in zip(fragment.spans, fragment.paragraph_offsets))
        return CaptionBlock(fragment.key, fragment.english, self.russian, state, source_map)


class _Worker:
    """One model on one thread, with one queued value per current fragment."""

    def __init__(self, factory, deliver):
        self._factory = factory
        self._deliver = deliver
        self._ready = Condition()
        self._pending = {}
        self._epoch = 0
        self._warmup = False
        self._closed = False
        self._failed = False
        self._running = False
        self._thread = None

    def _start(self):
        if self._thread is None:
            self._thread = Thread(target=self._run, name='quickmt', daemon=True)
            self._thread.start()

    def put(self, discard, requests):
        with self._ready:
            for key in discard:
                self._pending.pop(key, None)
            if self._closed or self._failed:
                return
            for request in requests:
                self._pending[request.key] = request
            if self._pending:
                self._start()
                self._ready.notify()

    def warmup(self):
        with self._ready:
            if self._closed:
                return
            self._warmup = True
            self._failed = False
            self._start()
            self._ready.notify()

    def reset(self, epoch):
        with self._ready:
            self._pending.clear()
            self._warmup = False
            self._failed = False
            self._epoch = epoch

    def close(self):
        with self._ready:
            self._closed = True
            self._pending.clear()
            self._ready.notify()

    def queue_load(self):
        with self._ready:
            oldest = min((request.queued_ns for request in self._pending.values()), default=None)
            age_ms = (perf_counter_ns() - oldest) / 1_000_000 if oldest is not None else 0
            return len(self._pending), self._running or self._warmup, age_ms

    def _run(self):
        engine = None
        while True:
            with self._ready:
                self._ready.wait_for(lambda: self._closed or self._warmup or bool(self._pending))
                if self._closed:
                    return
                epoch = self._epoch
                self._warmup = False
                request = self._pending.pop(next(iter(self._pending))) if self._pending else None
                self._running = True

            started = perf_counter_ns()
            try:
                if engine is None:
                    engine = self._factory()
                    engine.translate('Hello.')
                result = None
                if request is not None:
                    started = perf_counter_ns()
                    russian = engine.translate(request.english).strip()
                    if not russian:
                        raise ValueError('QuickMT вернула пустой перевод.')
                    result = TranslationResult(epoch, request, started, perf_counter_ns(), russian)
            except Exception as exc:
                engine = None
                with self._ready:
                    if epoch == self._epoch:
                        self._failed = True
                        self._pending.clear()
                result = TranslationResult(epoch, request, started, perf_counter_ns(), error=str(exc) or type(exc).__name__)

            with self._ready:
                self._running = False
                if result is None or self._closed or epoch != self._epoch:
                    continue
            self._deliver(result)


class TranslationController:
    """Session state on the caller's thread, with one asynchronous model owner.

    Calls to deliver run on the worker and must marshal back to the caller before
    accept. A reset invalidates all work from the old session, without joining
    the worker or reloading an already warm model. Finish drains current text.
    """

    def __init__(self, factory, deliver, *, final_only=False):
        self._worker = _Worker(factory, deliver)
        self._final_only = final_only
        self._epoch = 0
        self._version = 0
        self._lines = {}
        self._consumed = {}
        self._entries = {}
        self._sealed = []
        self._active = []
        self.error = ''

    @property
    def blocks(self):
        """Read the current ordered blocks without calling the worker."""
        return tuple(self._entries[key].block(self.error) for key in (*self._sealed, *self._active))

    def warmup(self):
        """Schedule model loading and one short inference in the background."""
        self._worker.warmup()

    def queue_load(self):
        """Sample pending count, worker activity and oldest pending age in ms."""
        return self._worker.queue_load()

    @property
    def draining(self):
        """Final text still awaiting a usable reply on the caller's thread."""
        return not self.error and any(entry.fragment.all_final and entry.translated_text != entry.fragment.english
                                      for entry in self._entries.values())

    def update(self, lines: tuple[LineView, ...], removed=()):
        """Apply a packet of line mutations before rebuilding the unresolved suffix."""
        if not lines and not removed:
            return
        for line_id in removed:
            self._lines.pop(line_id, None)
        for row in lines:
            if row.top[self._consumed.get(row.line_id, 0):].strip():
                self._lines[row.line_id] = row
            else:
                self._lines.pop(row.line_id, None)
        self._refresh()

    def _eligible(self, fragment):
        return not self._final_only or fragment.all_final

    def _queue(self, entry):
        fragment = entry.fragment
        return TranslationRequest(self._epoch, fragment.key, entry.version, fragment.english, perf_counter_ns())

    def _refresh(self, finish=False):
        pending = list(_plan_fragments(self._lines.values(), self._consumed, finish))
        remaining = {fragment.key for fragment in pending}
        discard = set(self._active) - remaining
        for key in discard:
            self._entries.pop(key)

        requests = []
        seal_prefix = True
        active = []
        for fragment in pending:
            version_changed = False
            key = fragment.key
            entry = self._entries.get(key)
            if entry is None:
                self._version += 1
                entry = self._entries[key] = _Entry(fragment, self._version, self._version)
                version_changed = True
            else:
                prior = entry.fragment
                version_changed = (prior.english != fragment.english
                                   or self._eligible(prior) != self._eligible(fragment))
                if version_changed:
                    self._version += 1
                    entry.version = self._version
                    if not _is_prefix(prior.english, fragment.english):
                        entry.valid_since = entry.version
                        entry.invalidated = entry.russian is not None or entry.invalidated
                        entry.russian = None
                        entry.translated_text = ''
                entry.fragment = fragment
            if version_changed and self._eligible(fragment) and entry.translated_text != fragment.english:
                requests.append(self._queue(entry))
            seal_prefix = seal_prefix and fragment.closed
            if seal_prefix:
                self._sealed.append(key)
                self._consume(fragment)
            else:
                active.append(key)
        self._active = active
        self._worker.put(discard, requests)

    def _consume(self, fragment):
        for line, _, end in fragment.spans:
            self._consumed[line] = end
            if not self._lines[line].top[end:].strip():
                self._lines.pop(line)

    def accept(self, result):
        """Publish an exact reply or a still-valid prefix before any newer reply."""
        if result.epoch != self._epoch:
            return False
        if result.error:
            self.error = result.error
            return True
        request = result.request
        entry = self._entries.get(request.key) if request is not None else None
        if (entry is None or not entry.valid_since <= request.version <= entry.version
                or request.version <= entry.translated_version
                or not _is_prefix(request.english, entry.fragment.english)):
            return False
        entry.russian = result.russian
        entry.translated_text = request.english
        entry.translated_version = request.version
        entry.invalidated = False
        return True

    def finish(self):
        """Close finalized remaining text after the ASR engine emits its flush."""
        self._refresh(finish=True)

    def retry(self):
        """Retry the local engine and all untranslated input after a user action."""
        self.error = ''
        self.warmup()
        self._worker.put([], [self._queue(entry) for entry in self._entries.values()
                              if self._eligible(entry.fragment) and entry.translated_text != entry.fragment.english])

    def reset(self):
        """Clear the transcript and invalidate requests and responses in flight."""
        self._epoch += 1
        self._lines.clear()
        self._consumed.clear()
        self._entries.clear()
        self._sealed.clear()
        self._active.clear()
        self.error = ''
        self._worker.reset(self._epoch)

    def close(self):
        """Stop taking work. A native model call already in progress can finish."""
        self._worker.close()
