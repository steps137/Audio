# Синтез тестовых записей через ElevenLabs

Основной путь для Nastasia и Ernesto — API ElevenLabs. Он работает из процесса синтеза независимо от состояния Chrome. Распознавание и сравнение готовых WAV выполняются локально.

## Подготовка аккаунта

1. В нужном аккаунте подтвердить голоса. Для Гали использовать **Nastasia**, ID `UrqGMRmIdd73BHEhBvt6`, и модель `eleven_multilingual_v2`. Для **Ernesto - Mexican-American Accent** скопировать точный ID через **My Voices → ⋯ → Copy voice ID**. В исходном `game-face` подтверждённый ID Ernesto отсутствует. [Handoff по Настасье](../handoffs/HANDOFF_galya_elevenlabs.md) · [Voice Library](https://elevenlabs.io/docs/eleven-creative/voices/voice-library)
2. Владелец аккаунта выдаёт один ключ с правами чтения голосов и синтеза речи. У всех доступных голосов аккаунта общий ключ, ID меняется отдельно. Ключ передаётся процессу как `ELEVENLABS_API_KEY`. Для этого проекта его можно один раз сохранить в Windows по команде ниже. [Настройка ключей](https://elevenlabs.io/docs/api-reference/authentication)
3. До синтеза вызвать `GET /v1/voices/{voice_id}` для обоих ID и сверить возвращённые имена. Для указанного ID Настасьи в проверенном аккаунте API возвращает имя `Ai.Nastasia`. Ernesto найден в Voice Library под ID `ZwLTvq6uCfb4W00YFl7F`. После добавления голоса в My Voices доступ подтверждает ответ API аккаунта. [Проверка голоса](https://elevenlabs.io/docs/api-reference/voices/get)

## Однократное сохранение ключа

В PowerShell из корня проекта запустить команду и вставить ключ в скрытый запрос.

```powershell
& '.\experiments\asr_long_benchmark\run_elevenlabs.ps1' -SaveKey
```

Для замены ранее сохранённого значения выполнить ту же команду с `-SaveKey -ReplaceKey`. В скрытый запрос вводится полный секретный ключ из окна создания API-ключа. Если сохранился только ID ключа, создать новый ключ с доступом к чтению голосов и синтезу речи. [Создание ключа ElevenLabs](https://elevenlabs.io/docs/help-center/technical/how-do-i-authorize-myself-using-an-api-key)

Ключ сохраняется в `%LOCALAPPDATA%\Audio\ElevenLabs\credential.clixml` вне репозитория. Windows шифрует его для текущего пользователя на этом компьютере. Команда сохранения запрашивает только ключ. При синтезе обёртка читает это хранилище и передаёт ключ дочернему процессу Python. Если ключ уже предоставлен процессу через `ELEVENLABS_API_KEY`, используется значение из окружения. [Шифрование учётных данных PowerShell](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.utility/export-clixml?view=powershell-5.1#example-3-encrypt-an-exported-credential-object)

## Генерация и результаты

Для каждой записи выполнить одну команду `POST /v1/text-to-speech/{voice_id}/with-timestamps?output_format=pcm_24000`. Из одного ответа сохранить 16-битный WAV, исходную и нормализованную разметку символов. Такое соответствие дублей требуется и для синхронизации губ, и для расчёта задержек по известной речи. Сохранить также точный текст, ID, модель и контрольную сумму текста. [Синтез с разметкой](https://elevenlabs.io/docs/api-reference/text-to-speech/convert-with-timestamps)

Из корня проекта. В каждой команде указывается ID нужного голоса. В этой паре идентификатор Nastasia уже задан, а ID Ernesto передаётся в `-ErnestoId` или `ELEVENLABS_ERNESTO_VOICE_ID`.

```powershell
$ernesto = Read-Host 'ID Ernesto из My Voices'
& '.\experiments\asr_long_benchmark\run_elevenlabs.ps1' -ErnestoId $ernesto
```

С параметром `-Preflight` та же команда только проверяет видимость двух голосов.

При доступе только через сайт владелец может озвучить тот же текст нужным голосом и скачать WAV из **History → Download → WAV**. Такой WAV подходит для сравнения качества. Посимвольная разметка из того же дубля нужна для соответствующих измерений задержки. [Инструкция по скачиванию](https://elevenlabs.io/docs/eleven-creative/playground/text-to-speech)
