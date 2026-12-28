# Audio

Project bootstrapped with common 5.7.2.

Локальные английские субтитры для звука с выбранного выхода Windows. В приложении используется Moonshine Medium Streaming. [Управление окном и диагностика](captions/README.md)

## Запуск на другой машине

Из корня проекта в PowerShell с установленным Python 3.12 x64 выполните:

```powershell
py -3.12 -m venv .cache/task-003/venv
$python = '.\.cache\task-003\venv\Scripts\python.exe'
& $python -m pip install -r captions/requirements.txt
$env:MOONSHINE_VOICE_CACHE = Join-Path (Get-Location).Path '.cache/moonshine'
& $python -m moonshine_voice.download --stt --language en --model-arch 5
$model = Join-Path $env:MOONSHINE_VOICE_CACHE 'download.moonshine.ai/model/medium-streaming-en/quantized_26_11_02'
.\Start-Captions.cmd --model-dir $model
```

Пакеты и модель скачиваются при подготовке. Для запуска с уже скачанной моделью передайте её папку через `--model-dir`. Для файловых аудиопроверок нужен FFmpeg и исходный набор синтетических записей соответствующего эксперимента. Настройка записи MP3 описана в инструкции приложения, если она доступна в используемой версии.

## Что хранится в Git

Исходный код, зависимости, правила проекта, постановки, отчёты и текстовые эталоны входят в репозиторий. Локальные окружения, веса, записи, архивы передачи и файлы результатов остаются вне Git. Ссылки в старых отчётах указывают пути к локальным данным. Для повтора замера восстановите его аудио и трассы из отдельного пакета материалов в этих путях.

Для агентской среды используются [профиль Common](PROJECT_PROFILE.yaml), [закреплённые версии Common](COMMON_LOCK.json) и [правила проекта](docs/context/PROJECT_RULES.md). Установленные копии навыков и локальные настройки провайдеров создаются отдельно от репозитория. Оконное приложение запускается независимо от агентской среды.
