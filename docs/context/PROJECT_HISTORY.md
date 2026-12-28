# PROJECT_HISTORY

Durable milestone and decision history. Keep entries compact and link to authoritative reports/contracts/revisions instead of copying their content.

## Initial state

- Project bootstrapped. The initial common version is recorded in the project README; the active common version and selected capabilities are recorded in PROJECT_PROFILE.yaml and COMMON_LOCK.json.

## 27 декабря 2026

- Развёрнута Moonshine Medium Streaming и проведён первый парный тест на CPU целевого Windows-ПК. Зафиксированы эталон, две записи, расшифровки и ошибки. Эти данные служат исходным измерением для последующей проверки системного захвата. [REPORT_001](../reports/REPORT_001_00_moonshine_first_test.md)

## 28 декабря 2026

- На двух длинных WAV выполнена матрица Moonshine, Nemotron INT8 и Qwen3-ASR INT8 с оценкой слов, границ, загрузки и задержек. Закреплён [порядок ElevenLabs](../contracts/elevenlabs_voice_synthesis.md). Генерация двух голосов из аккаунта ждёт доступа. [REPORT_002](../reports/REPORT_002_00_asr_long_benchmark.md)
- После подтверждения голосов добавлены Настасья и Ernesto. Итог включает 12 файловых прогонов и пословную задержку на двух WAV с разметкой ElevenLabs. [REPORT_002](../reports/REPORT_002_00_asr_long_benchmark.md)
- Реализовано нативное окно субтитров. На целевом Windows-ПК проверен путь от гарнитуры Realtek через WASAPI до Moonshine и окна Qt, с контролем прямой подачей того же WAV. [REPORT_003](../reports/REPORT_003_00_wasapi_moonshine.md)
- Окно субтитров получило компактную панель без заголовка Windows. Выбор выхода перенесён в меню вместе с экспортом и сбросом. При появлении новых подтверждённых строк окно прокручивает историю вниз. [Проверка компактного окна](../reports/REPORT_003_00_wasapi_moonshine.md#компактное-окно)
- Между текстовыми полями добавлен разделитель высоты. Зона перетаскивания краёв окна расширена до 12 логических пикселей. [Проверка разделителя и краёв](../reports/REPORT_003_00_wasapi_moonshine.md#разделитель-и-края-окна)
- Файловая проверка Moonshine на четырёх записях показала, что переход с 160/250 на 20/50 мс дал небольшой выигрыш по медиане и ухудшил хвост задержки на Настасье. Удержание одного слова при 160/250 мс сократило правки на обоих голосах ElevenLabs примерно на две трети ценой 155 мс по медиане. [REPORT_004](../reports/REPORT_004_00_moonshine_latency.md)
- На целевом CPU отдельно проверены четыре модели EN→RU и проведены два совместных прогона на модель для QuickMT и OPUS-MT. QuickMT рекомендована для следующего этапа по сохранности смысла. Её p95 готовности с Moonshine составил 400–829 мс на двух коротких прогонах по одному WAV. [REPORT_005](../reports/REPORT_005_00_local_translation_models.md)
- Английские субтитры получили ранний перенос устойчивого текста, статистику и запись MP3 по команде во время сеанса. На восьми трассах порция 3 сократила частоту обновлений. Подтверждены живой захват через Realtek и отдельно завершение MP3 на синтетическом PCM. [REPORT_006](../reports/REPORT_006_00_caption_stabilization_recording.md)
- Ветка `main` подготовлена к первой публикации. Из 12 исходных коммитов исключены 109 путей с генерируемыми материалами. Локальные записи и исходный Git-бандл сохранены. [REPORT_007](../reports/REPORT_007_00_github_repository_cleanup.md)
- В настройках субтитров добавлена сохраняемая прозрачность фона от 0% до 50%. Нативный прогон Qt подтвердил непрозрачность букв в обеих областях при смене фона. [REPORT_008](../reports/REPORT_008_00_caption_background_transparency.md)
- В верхнее окно добавлен локальный перевод QuickMT EN→RU с режимами EN / RU / EN+RU. Перевод предварительно устойчивого текста дал выигрыш на отдельных длинных репликах ценой дополнительных правок. Независимый прогон Windows Qt подтвердил сохранение выделения при объединении строк и сохранение последних финалов при штатном стопе. [REPORT_009](../reports/REPORT_009_00_quickmt_upper_captions.md)
