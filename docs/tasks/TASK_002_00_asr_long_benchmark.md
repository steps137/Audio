# TASK_002 · Модели ASR на длинном английском тексте

28 декабря 2026. Статус `PARTIAL`. Завершена матрица из трёх моделей и двух голосов OmniVoice. Ключ ElevenLabs и доступ к Настасье проверены. Синтез пары ждёт добавления Ernesto в My Voices. [Результаты](../reports/REPORT_002_00_asr_long_benchmark.md)

**Common** — проект `5.7.2` по `PROJECT_PROFILE.yaml` и `COMMON_LOCK.json`. Runtime `UNKNOWN`, команда `agents-common version --verbose` в начальной оболочке вернула `Access is denied`.

База `4807e6e`. Расширить [первый тест](../reports/REPORT_001_00_moonshine_first_test.md) на связный английский текст длиннее 500 слов, два установленных голоса OmniVoice и точные голоса Nastasia и Ernesto из ElevenLabs. Основания — [handoff по субтитрам](../handoffs/HANDOFF_26-12-27_local_english_captions.md), [handoff по Настасье](../handoffs/HANDOFF_galya_elevenlabs.md) и поручение владельца.

Модели — Moonshine Medium Streaming, NVIDIA Nemotron Speech Streaming EN 0.6B INT8 ONNX, Qwen3-ASR 0.6B INT8 ONNX. Неподдерживаемый на целевом ПК вариант явно пометить и приложить точный результат проверки запуска. Использовать общие файлы WAV. Сопоставить ошибки слов и границ предложений для всего текста и трёх групп длины. Отметить ошибки в терминах, именах, числах и отрицаниях. Измерить загрузку CPU, память, время первого вывода, задержку и отставание. Указать, какой временной ориентир доступен для каждой модели и записи. Результаты относятся к файловому прогону на целевом Windows-ПК.

Порядок подготовки дополнительных голосов закреплён в [контракте ElevenLabs](../contracts/elevenlabs_voice_synthesis.md). Для синтеза требуется доступ к ID Ernesto в аккаунте. Основной путь — API с сохранением WAV и разметки из одного ответа.
