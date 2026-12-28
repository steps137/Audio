# Локальные субтитры для Windows

Откройте [Start-Captions.cmd](../Start-Captions.cmd) и нажмите **Старт**. По умолчанию выбран текущий выход Windows. Другой выход можно выбрать через меню **☰ → Настройки**. **Стоп** завершает обработку принятых блоков. При сбое кнопка становится красной, а подсказка объясняет причину. Красный **Стоп** возвращает кнопку запуска после завершения потока. Если список выходов пуст, он открывает настройки, где можно нажать **Обновить**.

Звук всех приложений на выбранном выходе попадает в субтитры. Распознавание и перевод работают локально. Начало текущей реплики появляется вверху порциями и может уточниться до финала Moonshine. Продолжение видно внизу на английском. Если гипотеза расходится с верхом, продолжение этой реплики временно скрывается. Верх следует за новым текстом, пока полоса прокрутки находится внизу. Скопируйте выделенный фрагмент через `Ctrl+C`.

Кнопки **EN**, **RU** и **EN+RU** переключают язык верхней области вместе с историей. В **EN** виден оригинал и перевод готовится в фоне. В **RU** виден перевод. При исправлении английского текста только затронутая русская фраза временно заменяется на «Уточняется…». В **EN+RU** перевод расположен сразу под своей английской фразой. При запуске впервые выбран EN+RU. В следующий раз открывается последний режим. Экспорт всегда сохраняет финальные английские строки.

Флажок **☰ → Настройки → Показывать окно гипотез** скрывает нижнее поле и запоминается между запусками. Потяните разделитель для изменения высоты полей. С клавиатуры выберите разделитель через `Tab` и используйте стрелки `↑` и `↓`. Экспериментальные настройки меняют число подтверждений, размер порции и таймер. В режиме «Ожидание финала» верх показывает завершённые строки. Эти параметры применяются при следующем **Старте**.

**☰ → Настройки → Прозрачность фона** меняет фон обеих областей и рамки окна от 0% до 50%. Значение применяется сразу и сохраняется между запусками. При 0% фон сплошной. Текст субтитров остаётся непрозрачным.

В том же меню можно отдельно изменить **Размер основного текста** и **Размер подстрочника (EN+RU)**. Основной размер применяется к верхнему тексту в режимах EN и RU, к оригиналу в EN+RU и к тексту нижней панели. Размер подстрочника применяется к переводу под оригиналом. Оба значения действуют сразу и сохраняются между запусками.

Чтобы переместить окно, потяните за верхнюю панель. Размер меняется перетаскиванием краёв или углов. Зона захвата достигает 12 логических пикселей.

**☰ → Экспорт** сохраняет подтверждённый текст в выбранный файл UTF-8. **☰ → Сброс** сразу очищает оба текстовых поля. Текущий захват продолжается, и новые строки снова появляются в окне.

**☰ → Статистика** открывает показатели текущего или последнего сеанса в отдельном окне. Кнопка **Сохранить в Markdown…** сохраняет снимок чисел и настроек в UTF-8.

Во время захвата выберите **☰ → Начать запись аудио…** и укажите файл `.mp3`. Кнопка **● REC** доступна через `Tab`. Она останавливает запись, оставляя субтитры активными. **Стоп** и закрытие окна тоже завершают запись. Для MP3 нужен FFmpeg с `libmp3lame` в `C:\ffmpeg\bin` или в `PATH`.
## Установка

В PowerShell из корня проекта выполните следующую команду с установленным Python 3.12 x64. Установка пакетов обращается к PyPI.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& $python -m venv .cache/task-003/venv
& .\.cache\task-003\venv\Scripts\python.exe -m pip install -r captions/requirements.txt
.\Start-Captions.cmd
```

Ожидается локальная модель Moonshine Medium Streaming English `quantized_26_11_02`. На целевом ПК она лежит в `D:\AI\models\Moonshine\download.moonshine.ai\model\medium-streaming-en\quantized_26_11_02`. Для другой папки передайте `.\Start-Captions.cmd --model-dir "D:\path\to\model"`. [Подготовка модели](../docs/reports/REPORT_001_00_moonshine_first_test.md)

Для перевода используются веса QuickMT из `.cache/task-005/models/quickmt`. Если веса уже есть в другой папке, передайте `.\Start-Captions.cmd --quickmt-model-dir "D:\path\to\quickmt"`. Нужны файлы `config.json`, `model.bin`, `source_vocabulary.json`, `target_vocabulary.json`, `src.spm.model` и `tgt.spm.model`.

При первой установке можно скачать закреплённую ревизию существующим скриптом. Этому шагу нужны интернет и `huggingface_hub`. Последующие запуски читают веса из локальной папки.

```powershell
$python = '.\.cache\task-003\venv\Scripts\python.exe'
& $python -m pip install 'huggingface_hub==2.8.0'
& $python -B experiments/asr_long_benchmark/fetch_translation_models.py .cache/task-005/models quickmt --revision c1d88c45631270d507ec1a5bf6da1a0813f85cc1
.\Start-Captions.cmd
```

**Атрибуция модели** QuickMT EN→RU, QuickMT, CTranslate2 INT8, ревизия `c1d88c45631270d507ec1a5bf6da1a0813f85cc1`, [модель QuickMT](https://huggingface.co/quickmt/quickmt-en-ru/tree/c1d88c45631270d507ec1a5bf6da1a0813f85cc1), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

Если QuickMT не загрузилась, окно показывает причину и сохраняет доступ к английскому тексту. После восстановления файлов или зависимостей нажмите **Повторить**. Для запуска прежнего английского режима используйте `.\Start-Captions.cmd --translation off`. Параметр `--translation final` оставляет ранний английский текст и переводит только по финалам Moonshine.

Если основному окружению не хватает зависимостей QuickMT, на Windows с Python 3.12 приложение автоматически использует уже установленные локальные пакеты из окружения TASK_005. Для этой машины достаточно обычного запуска через [Start-Captions.cmd](../Start-Captions.cmd).

## Проверка на тестовом материале

Команды ниже используют подготовленные WAV из TASK_002. Нужен `ffmpeg` в `PATH`. Закончите звонки и остановите другие источники звука на выбранном выходе перед прогоном `loopback`. Результат содержит метрики в JSON. Снимок окна сохраняется только при явном `--snapshot`.

```powershell
$python = '.\.cache\task-003\venv\Scripts\python.exe'
& $python -B -m unittest captions.test_session
& $python -B -m captions.benchmark direct english_us --report .cache/task-003/direct.json
& $python -B -m captions.benchmark loopback english_us --report .cache/task-003/loopback.json
& $python -B -m captions.benchmark loopback nastasia --report .cache/task-003/nastasia.json
```

Для явного выбора устройства добавьте `--output` с уникальным фрагментом его названия. Для короткого теста паузы добавьте `--pause --limit 12` к `loopback english_us`. [Результаты TASK_003](../docs/reports/REPORT_003_00_wasapi_moonshine.md)

Демонстрация воспроизводит 24 секунды сохранённых событий в окне. Нижняя область скрывается на девятой секунде и возвращается на семнадцатой. На тринадцатой секунде Moonshine убирает слово `effect` из длинной реплики.

```powershell
& $python -B experiments/asr_long_benchmark/demo_stabilization.py
& $python -B experiments/asr_long_benchmark/compare_stabilization.py
```

Для сравнения трёх способов запуска на одном WAV используйте один и тот же темп воспроизведения. `--direct-rate` явно задаёт частоту прямой подачи PCM без открытия звукового устройства. Если нужен только файловый прогон с отрисовкой Qt, задайте `QT_QPA_PLATFORM=offscreen` в терминале, из которого запускаете эти команды.

```powershell
& $python -B -m captions.benchmark direct nastasia --direct-rate 48000 --limit 38 --translation off --report .cache/task-009/live/nastasia-off.json
& $python -B -m captions.benchmark direct nastasia --direct-rate 48000 --limit 38 --translation final --report .cache/task-009/live/nastasia-final.json
& $python -B -m captions.benchmark direct nastasia --direct-rate 48000 --limit 38 --translation early --report .cache/task-009/live/nastasia-early.json
```

Чтобы увидеть раннюю русскую строку и переключения EN → RU → EN+RU в одной истории, запустите команду в обычном терминале Windows без настройки `QT_QPA_PLATFORM=offscreen`. Вместо захвата звонка программа подаёт синтетическую запись напрямую в Moonshine. По окончании отрывка демонстрационное окно закроется.

```powershell
& $python -B -m captions.benchmark direct nastasia --direct-rate 16000 --limit 24 --translation early --demo-modes --report .cache/task-009/live/demo.json
```
