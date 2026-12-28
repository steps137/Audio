# Локальные английские субтитры для Windows

Откройте [Start-Captions.cmd](../Start-Captions.cmd) и нажмите **Старт**. По умолчанию выбран текущий выход Windows. Другой выход можно выбрать через меню **☰ → Настройки**. **Стоп** завершает обработку принятых блоков. При сбое кнопка становится красной, а подсказка объясняет причину. Красный **Стоп** возвращает кнопку запуска после завершения потока. Если список выходов пуст, он открывает настройки, где можно нажать **Обновить**.

Звук всех приложений на выбранном выходе попадает в субтитры. Распознавание работает локально. Новая подтверждённая строка прокручивает историю вниз, а текущее выделение сохраняется. Скопируйте выделенный фрагмент через `Ctrl+C`. Нижнее поле показывает предварительный текст. Потяните разделитель между полями вверх или вниз, чтобы изменить их высоту. С клавиатуры выберите разделитель через `Tab` и используйте стрелки `↑` и `↓`. Чтобы переместить окно, потяните за его верхнюю панель. Размер меняется перетаскиванием краёв или углов, зона захвата которых достигает 12 логических пикселей.

**☰ → Экспорт** сохраняет подтверждённый текст в выбранный файл UTF-8. **☰ → Сброс** сразу очищает оба текстовых поля. Текущий захват продолжается, и новые строки снова появляются в окне.

## Установка

В PowerShell из корня проекта выполните следующую команду с установленным Python 3.12 x64. Установка пакетов обращается к PyPI.

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& $python -m venv .cache/task-003/venv
& .\.cache\task-003\venv\Scripts\python.exe -m pip install -r captions/requirements.txt
.\Start-Captions.cmd
```

Ожидается локальная модель Moonshine Medium Streaming English `quantized_26_11_02`. На целевом ПК она лежит в `D:\AI\models\Moonshine\download.moonshine.ai\model\medium-streaming-en\quantized_26_11_02`. Для другой папки передайте `.\Start-Captions.cmd --model-dir "D:\path\to\model"`. [Подготовка модели](../docs/reports/REPORT_001_00_moonshine_first_test.md)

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
