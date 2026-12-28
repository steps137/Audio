"""Launch the local captions window: pythonw -m captions."""

import argparse
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

from .session import MODEL
from .window import CaptionWindow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', type=Path, default=MODEL)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    window = CaptionWindow(args.model_dir)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
