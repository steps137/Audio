"""Project Moonshine line observations into one ordered two-pane transcript."""

from collections import deque
from dataclasses import dataclass, field
import re


# Keep the lexical units used by TASK_004, including contractions and 3:30.
WORD = re.compile(r"\d+(?:[.,:/]\d+)+|[^\W_]+(?:[’'\-][^\W_]+)*", re.UNICODE)
WAIT_NS = 1_000_000_000


@dataclass(frozen=True)
class Settings:
    """Options captured at session start. The timer waits one monotonic second."""

    confirmations: int = 2
    portion: int = 3
    timer: bool = True
    final_only: bool = False


@dataclass(frozen=True)
class Observation:
    """One line from a returned ASR pass, with ordering in audio seconds."""

    line_id: int
    start_s: float
    text: str
    final: bool = False


@dataclass(frozen=True)
class LineView:
    """Two projections of a line, plus its preliminary or final state."""

    line_id: int
    start_s: float
    top: str
    tail: str
    final: bool
    diverged: bool = False
    tail_hidden: bool = False


def _prefix(left, right):
    for index, (before, after) in enumerate(zip(left, right)):
        if before != after:
            return index
    return min(len(left), len(right))


@dataclass
class _Line:
    observation: Observation
    versions: deque
    audio_end_s: float = -1
    shown: tuple[str, ...] = ()
    top: str = ''
    waiting_for: tuple[str, ...] = ()
    due: int | None = None
    view: LineView = field(init=False)

    def __post_init__(self):
        self.view = LineView(self.observation.line_id, self.observation.start_s, '', '', False)

    def render(self, settings, now_ns):
        item = self.observation
        text = item.text.strip()
        if item.final:
            self.due = None
            self.view = LineView(item.line_id, item.start_s, text, '', True)
            return

        words = tuple(WORD.finditer(text))
        tokens = tuple(word.group().casefold() for word in words)
        if settings.final_only:
            self.view = LineView(item.line_id, item.start_s, '', text, False)
            return

        # Both panes exclude the last lexical word until Moonshine completes.
        limit = max(0, len(words) - 1)
        ready = min([limit, *(_prefix(previous, tokens) for previous in self.versions)])
        if len(self.versions) < settings.confirmations:
            ready = 0
        growth = ready - len(self.shown)
        waiting_for = tokens[:len(self.shown) + 1] if settings.timer and growth > 0 else ()
        if self.waiting_for != waiting_for:
            self.waiting_for = waiting_for
            self.due = now_ns + WAIT_NS if waiting_for else None

        if growth >= settings.portion or (self.due is not None and now_ns >= self.due):
            self.shown = tokens[:ready]
            self.top = text[:words[ready].start()].rstrip()
            self.waiting_for = ()
            self.due = None

        diverged = tokens[:len(self.shown)] != self.shown
        has_tail = limit > len(self.shown)
        tail = text[words[len(self.shown)].start():words[limit].start()].rstrip() if has_tail and not diverged else ''
        if not self.shown and tail:
            tail = text[:words[limit].start()].rstrip()
        self.view = LineView(item.line_id, item.start_s, self.top, tail, False, diverged, diverged and has_tail)


class Stabilizer:
    """Single-worker state machine driven by audio frontiers and monotonic nanoseconds."""

    def __init__(self, settings=Settings()):
        self.settings = settings
        self._lines = {}
        self._active = {}

    @property
    def lines(self):
        """Immutable ordered snapshot, including completed lines."""
        return tuple(sorted((state.view for state in self._lines.values()),
                            key=lambda view: (view.start_s, view.line_id)))

    @property
    def deadline_ns(self):
        return min((state.due for state in self._active.values() if state.due is not None), default=None)

    def observe(self, observations, audio_end_s, now_ns):
        """Consume the latest version per line for one pass, returning changed rows."""
        latest = {}
        for item in observations:
            if item.final or item.line_id not in latest or not latest[item.line_id].final:
                latest[item.line_id] = item
        changed = []
        for key, item in latest.items():
            state = self._lines.get(key)
            if state is None:
                state = self._lines[key] = _Line(item, deque(maxlen=self.settings.confirmations))
                self._active[key] = state
            elif state.view.final:
                continue
            before = state.view
            state.observation = item
            if not item.final and audio_end_s > state.audio_end_s:
                state.audio_end_s = audio_end_s
                tokens = tuple(word.casefold() for word in WORD.findall(item.text))
                if not state.versions or tokens != state.versions[-1]:
                    if tokens in state.versions:
                        state.versions.remove(tokens)
                    state.versions.append(tokens)
            state.render(self.settings, now_ns)
            if item.final:
                del self._active[key]
            if state.view != before:
                changed.append(state.view)
        return tuple(changed)

    def tick(self, now_ns):
        """Recheck due partial transfers using the latest available hypotheses."""
        changed = []
        for state in self._active.values():
            if state.due is not None and now_ns >= state.due:
                before = state.view
                state.render(self.settings, now_ns)
                if state.view != before:
                    changed.append(state.view)
        return tuple(changed)

    def discard_active(self):
        """Cancel drafts and deadlines after a failed pass or a capture gap."""
        discarded = tuple(self._active)
        for key in discarded:
            del self._lines[key]
        self._active.clear()
        return discarded
