# Синтез тестовых записей через ElevenLabs

Основной путь для Nastasia и Ernesto — API ElevenLabs. Он работает из процесса синтеза независимо от состояния Chrome. Распознавание и сравнение готовых WAV выполняются локально.

## Подготовка аккаунта

1. В нужном аккаунте подтвердить голоса. Для Гали использовать **Nastasia**, ID `UrqGMRmIdd73BHEhBvt6`, и модель `eleven_multilingual_v2`. Для **Ernesto - Mexican-American Accent** скопировать точный ID через **My Voices → ⋯ → Copy voice ID**. В исходном `game-face` подтверждённый ID Ernesto отсутствует. [Handoff по Настасье](../handoffs/HANDOFF_galya_elevenlabs.md) · [Voice Library](https://elevenlabs.io/docs/eleven-creative/voices/voice-library)
2. Владелец аккаунта выдаёт ключ с доступом к чтению голосов и синтезу речи. Передать его процессу через хранилище секретов или переменную окружения `ELEVENLABS_API_KEY`. Хранить ключ вне чата, репозитория и браузерного кода. ID Ernesto можно передать отдельно как `ELEVENLABS_ERNESTO_VOICE_ID` или `--ernesto-id`. [Настройка ключей](https://elevenlabs.io/docs/api-reference/authentication)
3. До синтеза вызвать `GET /v1/voices/{voice_id}` для обоих ID и сверить возвращённые имена. HTTP-ответ подтверждает доступ именно в указанном аккаунте. [Проверка голоса](https://elevenlabs.io/docs/api-reference/voices/get)

## Генерация и результаты

Для каждой записи выполнить одну команду `POST /v1/text-to-speech/{voice_id}/with-timestamps?output_format=pcm_24000`. Из одного ответа сохранить 16-битный WAV, исходную и нормализованную разметку символов. Такое соответствие дублей требуется и для синхронизации губ, и для расчёта задержек по известной речи. Сохранить также точный текст, ID, модель и контрольную сумму текста. [Синтез с разметкой](https://elevenlabs.io/docs/api-reference/text-to-speech/convert-with-timestamps)

Из корня этого проекта, после подключения ключа к процессу и указания проверенного ID Ernesto:

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& $python experiments/asr_long_benchmark/elevenlabs.py --preflight
& $python experiments/asr_long_benchmark/elevenlabs.py `
  --reference docs/reports/assets/asr_long_benchmark/reference.txt `
  --output docs/reports/assets/asr_long_benchmark
```

При доступе только через сайт владелец может озвучить тот же текст нужным голосом и скачать WAV из **History → Download → WAV**. Такой WAV подходит для сравнения качества. Посимвольная разметка из того же дубля нужна для соответствующих измерений задержки. [Инструкция по скачиванию](https://elevenlabs.io/docs/eleven-creative/playground/text-to-speech)
