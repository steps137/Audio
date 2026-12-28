"""Run the local QuickMT English-to-Russian checkpoint on one worker."""

from importlib.util import find_spec
from pathlib import Path
import sys


DEFAULT_MODEL = Path(__file__).resolve().parents[1] / '.cache/task-005/models/quickmt'
CACHED_RUNTIME = DEFAULT_MODEL.parents[1] / 'venv/Lib/site-packages'
MODEL_FILES = (
    'config.json', 'model.bin', 'source_vocabulary.json', 'target_vocabulary.json',
    'src.spm.model', 'tgt.spm.model',
)
MAX_OUTPUT = 256


def _backend_classes():
    """Prefer installed dependencies, with the existing Windows benchmark as a fallback."""
    cached_path = str(CACHED_RUNTIME)
    use_cache = (sys.platform == 'win32' and sys.version_info[:2] == (3, 12)
                 and cached_path not in sys.path and CACHED_RUNTIME.is_dir()
                 and any(find_spec(package) is None for package in ('ctranslate2', 'sentencepiece')))
    if use_cache:
        # Append only while loading the backend, keeping the main venv's other packages first.
        sys.path.append(cached_path)
    try:
        from ctranslate2 import Translator
        from sentencepiece import SentencePieceProcessor

        return Translator, SentencePieceProcessor
    finally:
        if use_cache:
            sys.path.remove(cached_path)


class QuickMT:
    """Load a ready-to-run CTranslate2 checkpoint with its separate tokenizers.

    Construct and use the engine on a background worker. Threads are CPU
    threads per inference and beam_size sets the decoder search width. Loading
    requires only the supplied local files and the caption runtime dependencies.
    """

    def __init__(self, model_dir: Path, threads: int = 4, beam_size: int = 2):
        if threads < 1 or beam_size < 1:
            raise ValueError('QuickMT threads and beam size must be positive')
        model_dir = Path(model_dir).expanduser().resolve()
        missing = [name for name in MODEL_FILES if not (model_dir / name).is_file()]
        if missing:
            raise FileNotFoundError(
                f'Не найдены файлы QuickMT в {model_dir}: {", ".join(missing)}. '
                'Подготовьте локальные веса и укажите их папку (--quickmt-model-dir).'
            )

        try:
            translator, sentencepiece_processor = _backend_classes()
        except (ImportError, OSError) as exc:
            raise RuntimeError(
                'Не удалось загрузить зависимости QuickMT. '
                f'Установите зависимости из captions/requirements.txt. Подробности: {exc}'
            ) from exc

        try:
            self._source = sentencepiece_processor(model_file=str(model_dir / 'src.spm.model'))
            self._target = sentencepiece_processor(model_file=str(model_dir / 'tgt.spm.model'))
            self._engine = translator(
                str(model_dir), device='cpu', compute_type='int8',
                intra_threads=threads, inter_threads=1,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise RuntimeError(
                f'Не удалось открыть локальную модель QuickMT в {model_dir}. '
                f'Проверьте полноту и формат файлов CTranslate2. Подробности: {exc}'
            ) from exc
        self._beam_size = beam_size

    @property
    def compute_type(self) -> str:
        """Return the actual backend compute type for benchmark records."""
        return self._engine.compute_type

    def translate(self, source: str) -> str:
        """Translate one English fragment. Empty or whitespace-only input returns an empty string."""
        if not source.strip():
            return ''
        tokens = self._source.encode(source, out_type=str)
        result, = self._engine.translate_batch(
            [tokens], beam_size=self._beam_size, max_decoding_length=MAX_OUTPUT,
        )
        return self._target.decode(result.hypotheses[0])
