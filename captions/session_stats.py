"""Collect session-only measurements without persisting transcript or PCM."""

from difflib import SequenceMatcher

from .session import NANOSECONDS, Status
from .stabilizer import WORD
from .wasapi import BLOCK_SECONDS


class SessionStats:
    """Qt-owned counters. Update and interval times use the worker's monotonic clock."""

    def __init__(self, settings, now, output):
        self.settings = settings
        self.started = now
        self.output = output
        self.ended = None
        self.status = Status('loading')
        self.gaps = 0
        self.updates = 0
        self.upper_updates = 0
        self.lower_updates = 0
        self.paints = 0
        self.edits = self.over_one = self.over_two = self.depth = 0
        self.diverged = _Intervals()
        self.hidden = _Intervals()
        self._words = {}

    def observe_status(self, status):
        self.gaps += int(status.gap and not self.status.gap)
        if status.blocks < self.status.blocks:
            return
        self.status = status

    def observe_text(self, update):
        self.updates += 1
        now = update.event_ns
        for line in update.lines:
            key = line.line_id
            self.diverged.set(key, line.diverged, now)
            self.hidden.set(key, line.tail_hidden, now)
            new = [word.casefold() for word in WORD.findall(line.top)]
            old = self._words.get(key, [])
            before = [word for word, _ in old]
            if new != before:
                self._words[key] = self._revise(old, before, new, now)
            if line.final:
                self._words.pop(key, None)
        for key in update.removed:
            self.diverged.set(key, False, now)
            self.hidden.set(key, False, now)
            self._words.pop(key, None)

    def _revise(self, old, before, new, now):
        """Track changed word occurrences, keeping first exposure for equal spans."""
        prefix = 0
        for left, right in zip(before, new):
            if left != right:
                break
            prefix += 1
        current = old[:prefix]
        matcher = SequenceMatcher(None, before[prefix:], new[prefix:], autojunk=False)
        for kind, i, j, first, last in matcher.get_opcodes():
            i, j, first, last = i + prefix, j + prefix, first + prefix, last + prefix
            if kind == 'equal':
                current.extend(old[i:j])
                continue
            changed = max(j - i, last - first if j < len(old) else 0)
            if changed:
                self.depth = max(self.depth, len(old) - i)
                self.edits += changed
                for _, seen in old[i:j]:
                    age = now - seen
                    self.over_one += age > NANOSECONDS
                    self.over_two += age > 2 * NANOSECONDS
            current.extend((word, now) for word in new[first:last])
        return current

    def rows(self, now):
        """Return display/export labels with values and units, without user text."""
        end = self.ended if self.ended is not None else now
        status = self.status
        settings = self.settings
        mode = 'Ожидание финала' if settings.final_only else 'Мягкая стабилизация'
        timer = '1 с' if settings.timer else 'выкл.'
        options = f'{settings.confirmations} подтв. · от {settings.portion} слов · таймер {timer}'
        average = status.wait_total_ms / status.blocks if status.blocks else 0
        return [
            ('Сеанс', 'Завершён' if self.ended is not None else 'Активен'),
            ('Длительность', f'{(end - self.started) / NANOSECONDS:.2f} с'),
            ('Выход Windows', self.output.name),
            ('Формат захвата', f'{self.output.rate} Гц · {self.output.channels} канал(а)'),
            ('Распознавание', f'Moonshine Medium Streaming · {BLOCK_SECONDS * 1000:.0f}/250 мс'),
            ('Режим', mode if settings.final_only else f'{mode} · {options}'),
            ('Пакеты изменений распознавания', str(self.updates)),
            ('Изменения текста Qt (верх / низ)', f'{self.upper_updates} / {self.lower_updates}'),
            ('Обработанные события paint Qt (обе области)', str(self.paints)),
            ('Правки показанных слов', str(self.edits)),
            ('Правки слов старше 1 / 2 с', f'{self.over_one} / {self.over_two}'),
            ('Максимальная глубина правки от конца строки', f'{self.depth} слов'),
            ('Разрывы аудио', str(self.gaps)),
            ('Обработанные блоки', str(status.blocks)),
            ('Ожидание блока в очереди (среднее / максимум)', f'{average:.2f} / {status.wait_max_ms:.2f} мс'),
            ('Расхождение верха (интервалы · суммарно по строкам)', self.diverged.label(end)),
            ('Скрытие спорного хвоста (интервалы · суммарно по строкам)', self.hidden.label(end)),
        ]


class _Intervals:
    """Independent spans per line. Concurrent intervals are summed."""

    def __init__(self):
        self.started = {}
        self.count = self.total = 0

    def set(self, key, active, now):
        if active and key not in self.started:
            self.started[key] = now
            self.count += 1
        elif not active and key in self.started:
            self.total += now - self.started.pop(key)

    def label(self, now):
        seconds = (self.total + sum(now - start for start in self.started.values())) / NANOSECONDS
        return f'{self.count} · {seconds:.2f} с'
