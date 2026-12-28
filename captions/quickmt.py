"""Run the local QuickMT English-to-Russian checkpoint on one worker."""

from pathlib import Path


DEFAULT_MODEL = Path(__file__).resolve().parents[1] / '.cache/task-005/models/quickmt'
MODEL_FILES = (
    'config.json', 'model.bin', 'source_vocabulary.json', 'target_vocabulary.json',
    'src.spm.model', 'tgt.spm.model',
)
MAX_OUTPUT = 256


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
            import ctranslate2
            import sentencepiece
        except (ImportError, OSError) as exc:
            raise RuntimeError(
                'Не удалось загрузить зависимости QuickMT. '
                f'Установите зависимости из captions/requirements.txt. Подробности: {exc}'
            ) from exc

        try:
            self._source = sentencepiece.SentencePieceProcessor(model_file=str(model_dir / 'src.spm.model'))
            self._target = sentencepiece.SentencePieceProcessor(model_file=str(model_dir / 'tgt.spm.model'))
            self._engine = ctranslate2.Translator(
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
