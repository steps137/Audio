"""Launch the local captions window: pythonw -m captions."""

import argparse
from functools import partial
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

from .session import MODEL
from .window import CaptionWindow


def _quickmt(model_dir, threads, beam_size):
    """Import and open the local translation model from the translation worker."""
    from .quickmt import DEFAULT_MODEL, QuickMT

    return QuickMT(DEFAULT_MODEL if model_dir is None else model_dir, threads=threads, beam_size=beam_size)


def _positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError('expected a positive integer')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', type=Path, default=MODEL)
    parser.add_argument('--translation', choices=('early', 'final', 'off'), default='early',
                        help='Translate stable previews and finals, finals only, or show English without translation.')
    parser.add_argument('--quickmt-model-dir', type=Path, help='Local QuickMT model directory.')
    parser.add_argument('--quickmt-threads', type=_positive_int, default=4, help='CPU threads for QuickMT (default: 4).')
    parser.add_argument('--quickmt-beam-size', type=_positive_int, default=2, help='QuickMT beam size (default: 2).')
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    translator = partial(_quickmt, args.quickmt_model_dir, args.quickmt_threads, args.quickmt_beam_size)
    window = CaptionWindow(args.model_dir, translator_factory=translator, translation_policy=args.translation)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
