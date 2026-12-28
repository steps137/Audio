"""Show a 24-second TASK_004 trace fragment in the product's Qt caption window."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

from compare_stabilization import POLICIES, read_gzip, replay
from captions.session import TextUpdate
from captions.stabilizer import LineView
from captions.window import CaptionWindow


TRACE = Path('docs/reports/assets/moonshine_latency/full/medium.a.english_us.r1.json.gz')
BEGIN_S, END_S = 94, 118


def update(rows, audio_end_s):
    lines = tuple(LineView(**{key: value for key, value in row.items() if key != 'draft'}) for row in rows)
    return TextUpdate((), '', None, perf_counter_ns(), audio_end_s, lines)


def main():
    _, _, frames, _, _ = replay(read_gzip(TRACE), POLICIES['2x3-timer'])
    app = QApplication([])
    with TemporaryDirectory() as temporary:
        settings = QSettings(str(Path(temporary) / 'demo.ini'), QSettings.Format.IniFormat)
        window = CaptionWindow(Path(), enumerate_outputs=lambda: [], preferences=settings)
        window.toggle.setEnabled(False)
        window.toggle.setText('Демо')
        window.toggle.setStyleSheet('')
        window.toggle.setAccessibleDescription('Воспроизведение сохранённой трассы')
        previous = {}
        for frame in frames:
            if frame['wall_s'] < BEGIN_S:
                previous.update((row['line_id'], row) for row in frame['lines'] if not row['final'])
                for row in frame['lines']:
                    if row['final']:
                        previous.pop(row['line_id'], None)
            elif frame['wall_s'] <= END_S:
                at_ms = round(1000 * (frame['wall_s'] - BEGIN_S))
                QTimer.singleShot(at_ms, window,
                                  lambda frame=frame: window.on_text(update(frame['lines'], frame['audio_end_s'])))
            else:
                break
        window.on_text(update(previous.values(), BEGIN_S))
        QTimer.singleShot(9_000, window, lambda: window.show_draft.setChecked(False))
        QTimer.singleShot(17_000, window, lambda: window.show_draft.setChecked(True))
        window.show()
        return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
