# TASK_001 · Первый тест Moonshine на двух голосах

27 декабря 2026. Статус `PARTIAL`. Установка, синтез двух записей и прогон выполнены на целевом ПК. Степень выраженности синтетического акцента остаётся `NOT_VERIFIED`.

**Common** — проект `5.7.2` по `PROJECT_PROFILE.yaml` и `COMMON_LOCK.json`. Runtime `UNKNOWN`, команда `agents-common version --verbose` при старте вернула `Access is denied`.

## Что проверяем

Распознаёт ли Moonshine Medium Streaming на CPU один и тот же английский текст, прочитанный двумя голосами OmniVoice. [Задача](../tasks/TASK_001_00_moonshine_first_test.md) · [Исходный handoff](../handoffs/HANDOFF_26-12-27_local_english_captions.md)

## Результаты

Moonshine закончил оба потока. На записи с американским произношением получилось **17 ошибок на 292 слова**, на записи с настройкой индийского акцента — **30 ошибок на 292 слова**. Разница составила **4,45 процентного пункта**. Обе записи — монофонический WAV с частотой 24 кГц и глубиной 16 бит.

| Запись и расшифровка | Длительность, с | Замены | Пропуски | Вставки | WER |
|---|---:|---:|---:|---:|---:|
| [Американское произношение](assets/moonshine_first_test/english_us.wav) · [текст](assets/moonshine_first_test/english_us.transcript.txt) | 100,47 | 14 | 1 | 2 | 5,82 % |
| [Индийский акцент](assets/moonshine_first_test/english_indian_accent.wav) · [текст](assets/moonshine_first_test/english_indian_accent.transcript.txt) | 101,09 | 23 | 0 | 7 | 10,27 % |

В обеих расшифровках сохранились 14 запросов из 200, 40 секунд, время 3:30 и сроки Friday и Monday. Запрет повторять платежи тоже сохранился. В записи с индийским акцентом `without using the database` превратилось в `with the code using the database`, а `certificate update` — в `scientific update`. В американском варианте `error rate` превратилось в `arrow rates`. [Эталон](assets/moonshine_first_test/reference.txt) · [Пословное выравнивание, временные сведения и SHA-256](assets/moonshine_first_test/metrics.json)

Первый непустой текст появился около 1,19 с от начала виртуального воспроизведения в каждом прогоне. Максимальное отставание подачи блока от расписания составило 0,49 с и 0,78 с соответственно. Поэтому 1× описывает заданный темп, а фактическую своевременность блоков характеризует отдельный показатель отставания. Числа относятся к одному запуску каждого файла на интерфейсе библиотеки.

Качество оценивалось по одному синтетическому тексту. Ручная сверка произнесённых слов и оценка силы акцента на слух имеют статус `NOT_VERIFIED`. WER здесь включает возможные отклонения синтеза от сценария. Захват с системного выхода Windows и независимая приёмка имеют статус `NOT_RUN`.

## Данные и метод

Эталон — оригинальный текст в стиле интервью. В него включены числа, сроки, имя и отрицания, чтобы отдельно проверить ошибки, меняющие смысл. Оба WAV синтезированы локальной OmniVoice с одним текстом и одинаковыми параметрами. Для первого голоса задано американское произношение, для второго — индийский акцент. Голоса синтетические, поэтому влияние акцента, тембра и особенностей синтеза в этом опыте измеряется совместно. [Эталонный текст](assets/moonshine_first_test/reference.txt) · [Настройки Voice Design](https://github.com/k2-fsa/OmniVoice/blob/master/docs/voice-design.md#english-accent)

Moonshine получает аудио блоками по 100 мс, по времени записанного звука. Нижняя граница интервала обновления — 500 мс. После последнего блока закрывается поток и считывается итоговый текст. Отмечается время первого непустого события от начала виртуального воспроизведения WAV. Это контроль потокового режима на уровне библиотеки. Пословная задержка и задержка до показа в интерфейсе требуют отдельного измерения.

WER — сумма замен, пропусков и вставок слов при оптимальном выравнивании, делённая на число слов в эталоне. Игнорируются регистр и пунктуация. Записи чисел из теста и времени `3:30` или `3.30` приводятся к словам. Отрицательные сокращения `couldn't`, `didn't`, `hadn't` заменяются на полные формы. Остальные расхождения остаются в расчёте. [Скрипт прогона и выравнивания](../../experiments/moonshine_first_test/benchmark.py)

## Проверка подготовки материала

- В Windows локальный Moonshine загрузил Medium Streaming и корректно завершил поток с полусекундой тишины без текста. Отдельный контроль с голосом Microsoft Zira Desktop распознан без ошибок нормализованного текста.
- Ранний короткий тест OmniVoice с синтетическими голосовыми образцами и 8 шагами дал много расхождений. Преобразование этих файлов в 16 кГц сохранило проблему. Для основной пары выбраны 24 шага и встроенные настройки акцента OmniVoice. На одной короткой пробной фразе этот режим дал 0 ошибок на 12 словах для каждого голоса.

## Воспроизведение

Проверенная машина — Windows x64, сборка 26300, Intel Core Ultra 5 125H. Для прогона использованы Moonshine Voice `0.1.6`, Medium Streaming, архитектура `5`, сборка `quantized_26_11_02`. Генерация использовала существующую OmniVoice `0.2.1`, PyTorch `2.8.0+cpu`, шесть потоков, 24 шага, начальное значение генератора `721` и динамическое квантование линейных слоёв трансформера в памяти. Python на этой машине сообщает версию `3.12.0rc3`. [Moonshine Voice для Windows](https://pypi.org/project/moonshine-voice/0.1.6/) · [Скрипт синтеза](../../experiments/moonshine_first_test/generate.py)

Команды ниже запускаются из корня проекта. Первая группа нужна при повторной установке. Каталог модели указан по местному соглашению о хранении весов.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& $python -m venv .cache/task-001/first-run/venv
$asr = '.\.cache\task-001\first-run\venv\Scripts\python.exe'
& $asr -m pip install moonshine-voice==0.1.6
$env:MOONSHINE_VOICE_CACHE = 'D:\AI\models\Moonshine'
& $asr -m moonshine_voice.download --stt --language en --model-arch 5
```

```powershell
$omni = 'D:\AI\models\OmniVoice\.venv\Scripts\python.exe'
$asr = '.\.cache\task-001\first-run\venv\Scripts\python.exe'
$model = 'D:\AI\models\Moonshine\download.moonshine.ai\model\medium-streaming-en\quantized_26_11_02'
$assets = 'docs/reports/assets/moonshine_first_test'
$output = '.cache/task-001/first-run/recheck'
& $omni experiments/moonshine_first_test/generate.py --weights 'D:\AI\models\OmniVoice\weights' `
  --reference "$assets/reference.txt" --output $output --int8
& $asr experiments/moonshine_first_test/benchmark.py --model $model --reference "$assets/reference.txt" `
  --output $output "$output/english_us.wav" "$output/english_indian_accent.wav"
```

Для перепроверки сохранённых аудио достаточно передать во вторую команду `$assets/english_us.wav` и `$assets/english_indian_accent.wav`.

## Продолжение

Возобновлять работу по [состоянию проекта](../context/PROJECT_STATE.md) и сохранённой паре WAV. Следующий сценарий — воспроизведение файлов через фактический звуковой выход Windows, захват средствами WASAPI и сравнение с результатами прямой подачи.
