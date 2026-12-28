# TASK_002 · Точность и задержки ASR на четырёх английских записях

28 декабря 2026. Статус `COMPLETE` для файлового сравнения. Выполнены 12 прогонов на целевом Windows-ПК. [Задача](../tasks/TASK_002_00_asr_long_benchmark.md) · [Сводные данные](assets/asr_long_benchmark/results/summary.json)

**Common** — проект `5.7.2` по `PROJECT_PROFILE.yaml` и `COMMON_LOCK.json`. Runtime `UNKNOWN`, команда `agents-common version --verbose` в начальной оболочке вернула `Access is denied`.

## Результат

**Moonshine — выбор для живых субтитров на этом ПК.** Первый текст появился через 0,71–0,77 с, средняя загрузка составила 4,8–7,0 % CPU. **Для итоговой расшифровки точнее Qwen3-ASR.** Общий WER составил 2,87 %. На проверенной сборке результат первого чанка появлялся через 10,48–30,07 с. У Nemotron стабильный текст на отдельных словах появился быстрее, чем у Moonshine, на двух записях с посимвольной разметкой. При этом средняя загрузка Nemotron составила 42,6–44,9 %, а число ошибок границ было самым высоким.

## Материал

Один связный рассказ об аварии платёжной системы. **592 слова, 33 предложения.** В тексте есть вложенные придаточные, условные конструкции, имена, числа, сроки, отрицания и технические термины. Короткий класс 1–9 слов, 11 предложений и 57 слов. Средний 10–19 слов, 11 предложений и 201 слово. Длинный 20 слов и больше, 11 предложений и 334 слова. [Эталон](assets/asr_long_benchmark/reference.txt)

- [Американский OmniVoice, 235,91 с](assets/asr_long_benchmark/english_us.wav)
- [Индийский OmniVoice, 231,63 с](assets/asr_long_benchmark/english_indian_accent.wav)
- [Настасья, 192,21 с](assets/asr_long_benchmark/nastasia.wav)
- [Ernesto, 224,35 с](assets/asr_long_benchmark/ernesto.wav)

Для пары OmniVoice использованы прежние настройки произношения, 24 шага, динамическое квантование в памяти и восемь потоков. Предложения синтезированы по одному и склеены с дополнительными паузами 170 мс. Для Настасьи и Ernesto использована `eleven_multilingual_v2`, весь текст на голос отправлен одним запросом. Оба ID подтверждены в аккаунте. Аудио и посимвольная разметка взяты из одного ответа. Различия между четырьмя записями включают темп, произношение и способ синтеза. [Скрипт OmniVoice](../../experiments/asr_long_benchmark/synthesize.py) · [Порядок ElevenLabs](../contracts/elevenlabs_voice_synthesis.md)

## Точность и разбиение на предложения

WER — сумма замен, пропусков и вставок слов, делённая на число слов эталона. В общем результате у каждой модели 2368 слов. Пунктуация, регистр и согласованные способы записи чисел при расчёте WER нормализованы. Слова в каждой группе оценивались по глобальному выравниванию итогового текста.

| Модель | Американский | Индийский | Настасья | Ernesto | WER общий |
|---|---:|---:|---:|---:|---:|
| Moonshine | 8,28 % | 13,85 % | 2,87 % | 1,52 % | 6,63 % |
| Nemotron | 7,94 % | 10,81 % | 1,35 % | 3,04 % | 5,79 % |
| Qwen3-ASR | 3,21 % | 7,09 % | 0,51 % | 0,68 % | 2,87 % |

В таблице по длинам после WER указаны пропущенные и лишние границы предложений. На четырёх WAV в эталоне 128 внутренних границ. Переносы строк и границы чанков сами по себе точек не добавляют.

| Модель | Короткие, 228 слов | Средние, 804 слова | Длинные, 1336 слов | Границы всего, пропущено / лишних |
|---|---:|---:|---:|---:|
| Moonshine | 3,07 % · 5 / 0 | 4,48 % · 4 / 5 | 8,53 % · 1 / 24 | 10 / 29 |
| Nemotron | 10,09 % · 29 / 0 | 4,73 % · 24 / 2 | 5,69 % · 14 / 10 | 67 / 12 |
| Qwen3-ASR | 0,88 % · 5 / 0 | 2,74 % · 3 / 9 | 3,29 % · 1 / 11 | 9 / 20 |

- **Moonshine** добавила 63 слова, пропустила 3 и заменила 91. На индийском OmniVoice `might charge the customer twice` превратилась в самостоятельное `I charged the customer twice`. На Ernesto `Across three availability zones` стало началом отдельной фразы из-за дополнительной точки. Из 29 лишних границ 24 пришлись на длинные предложения.
- **Nemotron** пропустила 70 слов, добавила 5 и заменила 62. На Ernesto выпало вводное `Although`, а граница после `three availability zones` исчезла. На Настасье выпало `whose response`, и `had been lost` стало относиться к запросу. Из 128 границ модель пропустила 67.
- **Qwen3-ASR** заменила 53 слова, пропустила 5 и добавила 10. Сохранила все 40 заранее отмеченных чисел и сроков, но на Ernesto превратила `idempotency key` в `idempotent seek`. Этот термин Qwen3-ASR исказила во всех четырёх записях, Moonshine — в трёх, Nemotron — в одной. По всему списку профильных выражений Nemotron сохранила 60 из 64 в точной нормализованной форме, Qwen3-ASR — 57, Moonshine — 54. Поэтому низкий WER сам по себе не гарантирует точного сохранения термина.

Ошибки описаны по текстам и выравниванию. Там, где отклонение повторяется у нескольких моделей на одной записи, вклад синтеза требует отдельного прослушивания. [Подсчёт ошибок и границ](../../experiments/asr_long_benchmark/score.py)

## Производительность

Windows x64, сборка `26300`, Intel Core Ultra 5 125H, 18 логических CPU. Модели получают моно 16 кГц блоками по 160 мс по расписанию 1×. Модель загружалась один раз перед двумя голосами в каждой серии. Время первого текста отсчитано от начала подачи WAV и исключает загрузку весов. CPU — доля всех логических CPU, p95 рассчитан по окнам около 250 мс. Память — максимум наблюдавшегося рабочего набора, в МиБ. Диапазоны показывают крайние значения отдельных прогонов.

| Модель | CPU среднее / p95, % | Пик памяти, МиБ | Первый текст, с | Финал после конца WAV, с | Макс. отставание подачи, с | p95 до стабильного конца предложения, с · покрытие |
|---|---:|---:|---:|---:|---:|---:|
| Moonshine | 4,8–7,0 / 14,4–16,7 | 706 | 0,71–0,77 | 0,15–0,43 | 0,85 | 1,23–1,96 · 129/132 |
| Nemotron | 42,6–44,9 / 52,4–54,3 | 795 | 1,01–1,60 | 0,36–0,72 | 2,13 | 0,91–2,07 · 125/132 |
| Qwen3-ASR | 7,8–14,7 / 30,9–36,9 | 2372 | 10,48–30,07 | 2,57–10,21 | 10,69 | 12,86–28,47 · 128/132 |

Moonshine и Nemotron выводят промежуточные гипотезы. Сборка Qwen3-ASR работает с готовыми чанками, которые закрываются по тишине после 8 с или принудительно к 20 с. На Настасье первый чанк достиг 20 с и декодировался ещё около 10 с. На Ernesto он закрылся на 8 с и дал текст через 10,48 с с начала WAV. Оба результата включают работу разделителя и модели.

### Задержка отдельных слов на Настасье и Ernesto

Метки конца слова взяты из посимвольной разметки ElevenLabs. Первое появление — первое совпадение в упорядоченной видимой гипотезе. Стабильное появление — момент, после которого совпадение сохранялось до итогового текста. Повторы сопоставляются по позиции в последовательности с допуском 80 мс к разметке начала слова. Учитываются слова, совпавшие с эталоном в финале. Стабильность определяется ретроспективно. В таблице время ответа библиотеки, до показа текста на экране, p50 и p95.

| Модель | Голос | Первое появление p50 / p95, с | Стабильное появление p50 / p95, с | Слов измерено |
|---|---|---:|---:|---:|
| Moonshine | Настасья | 0,87 / 1,58 | 0,87 / 1,58 | 591/592 |
| Moonshine | Ernesto | 0,80 / 1,31 | 0,80 / 1,31 | 586/592 |
| Nemotron | Настасья | 0,65 / 1,01 | 0,65 / 1,01 | 584/592 |
| Nemotron | Ernesto | 0,66 / 1,07 | 0,66 / 1,07 | 574/592 |
| Qwen3-ASR | Настасья | 12,41 / 25,53 | 12,41 / 25,53 | 589/592 |
| Qwen3-ASR | Ernesto | 7,78 / 13,87 | 7,78 / 13,87 | 588/592 |

Разметка OmniVoice оценена по огибающей и годится для времени конца предложения. Для этих двух записей пословные задержки остаются без замера. [Времена по словам](assets/asr_long_benchmark/results/word_latency_elevenlabs.json) · [Алгоритм](../../experiments/asr_long_benchmark/word_latency.py)

## Расшифровки и воспроизведение

| Модель | Американский | Индийский | Настасья | Ernesto |
|---|---|---|---|---|
| Moonshine | [текст](assets/asr_long_benchmark/results/moonshine.english_us.txt) · [JSON](assets/asr_long_benchmark/results/moonshine.english_us.json) | [текст](assets/asr_long_benchmark/results/moonshine.english_indian_accent.txt) · [JSON](assets/asr_long_benchmark/results/moonshine.english_indian_accent.json) | [текст](assets/asr_long_benchmark/results/moonshine.nastasia.txt) · [JSON](assets/asr_long_benchmark/results/moonshine.nastasia.json) | [текст](assets/asr_long_benchmark/results/moonshine.ernesto.txt) · [JSON](assets/asr_long_benchmark/results/moonshine.ernesto.json) |
| Nemotron | [текст](assets/asr_long_benchmark/results/nemotron.english_us.txt) · [JSON](assets/asr_long_benchmark/results/nemotron.english_us.json) | [текст](assets/asr_long_benchmark/results/nemotron.english_indian_accent.txt) · [JSON](assets/asr_long_benchmark/results/nemotron.english_indian_accent.json) | [текст](assets/asr_long_benchmark/results/nemotron.nastasia.txt) · [JSON](assets/asr_long_benchmark/results/nemotron.nastasia.json) | [текст](assets/asr_long_benchmark/results/nemotron.ernesto.txt) · [JSON](assets/asr_long_benchmark/results/nemotron.ernesto.json) |
| Qwen3-ASR | [текст](assets/asr_long_benchmark/results/qwen.english_us.txt) · [JSON](assets/asr_long_benchmark/results/qwen.english_us.json) | [текст](assets/asr_long_benchmark/results/qwen.english_indian_accent.txt) · [JSON](assets/asr_long_benchmark/results/qwen.english_indian_accent.json) | [текст](assets/asr_long_benchmark/results/qwen.nastasia.txt) · [JSON](assets/asr_long_benchmark/results/qwen.nastasia.json) | [текст](assets/asr_long_benchmark/results/qwen.ernesto.txt) · [JSON](assets/asr_long_benchmark/results/qwen.ernesto.json) |

Версии — Moonshine Voice `0.1.6`, Medium Streaming `quantized_26_11_02`, Sherpa-ONNX `2.0.4`, Nemotron EN INT8 `560ms-2026-04-25`, Qwen3-ASR INT8 `2026-03-25`, psutil `7.2.2`. Moonshine обновляла гипотезы с нижним пределом 250 мс. Nemotron использовала окно 560 мс. Для Sherpa-ONNX задано четыре потока.

```powershell
$asr = '.\.cache\task-002\long-run\venv\Scripts\python.exe'
& 'experiments/asr_long_benchmark/run_matrix.ps1' -Python $asr
& $asr experiments/asr_long_benchmark/word_latency.py docs/reports/assets/asr_long_benchmark
```

Для новой среды из корня проекта сначала выполнить установку. Загрузка Moonshine описана в [первом отчёте](REPORT_001_00_moonshine_first_test.md).

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& $python -m venv .cache/task-002/long-run/venv
$asr = '.\.cache\task-002\long-run\venv\Scripts\python.exe'
& $asr -m pip install moonshine-voice==0.1.6 sherpa-onnx==2.0.4 psutil==7.2.2
& $asr experiments/asr_long_benchmark/fetch_models.py --models 'D:\AI\models' `
  --cache '.cache/task-002/long-run/downloads' nemotron qwen
```

[Потоковый прогон](../../experiments/asr_long_benchmark/run.py) · [Экспорт Nemotron](https://k2-fsa.github.io/sherpa/onnx/nemo/nemotron-streaming.html) · [ONNX API Qwen3-ASR](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/offline-qwen3-asr-decode-files.py)

## Границы результата

Измерен файловый тракт на четырёх синтетических записях. Источники синтеза и паузы различаются. Замеры на живом захвате Windows, задержка интерфейса, 30-минутный прогон, ручная оценка выраженности акцента и независимая приёмка остаются за рамками этой проверки. [Текущее состояние и следующий шаг](../context/PROJECT_STATE.md)

Подтверждены SHA-256 всех четырёх WAV и порядок событий распознавания. Пересчитаны метрики всех 12 прогонов и пословные задержки шести прогонов по WAV ElevenLabs. Прошли семь авторских проверок расчёта и сверки голосов.
