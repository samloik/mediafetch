# Решения и заметки по mediafetch

## Зачем

Пользователь: «мы строим архитектуру для скачивания — каждый проект может использовать её для
своих целей»; первыми пунктами — таймер обновления cookies и разное качество видео по проектам.

До этого: cookies YouTube — один файл `~/programs/download-video-from-youtube/youtube_cookies.txt`
на 4 проекта, каждый процесс yt-dlp перезаписывает его без блокировки; качество — хардкод
(720p) в каждом проекте по-своему.

## Принятые решения (20.12.2026)

- **Один владелец cookies** — `~/.config/mediafetch/youtube_cookies.txt` (0600). Доступ через
  `CookieJar`: `flock` на отдельном `.lock`-файле, копия для yt-dlp во временном каталоге,
  слияние обратно по `(domain, path, name)` (больше срок; пустое новое не затирает живое).
  Старый путь сделан симлинком на новый файл — четыре проекта работают без правок, пока не
  перейдут на `mediafetch`.
- **Таймер**: `mediafetch cookies tick` каждые 6 часов (плюс через 3 мин после старта) —
  user-юниты `mediafetch-cookies.{service,timer}`. Tick: подхватить свежий экспорт из
  `/media/sf_Shared-folder/youtube_cookies.txt` (общая папка VirtualBox; берём, если файл
  новее рабочих cookies) → refresh через yt-dlp (на копии, под flock) → статус `cookies.json`
  → при проблеме Telegram-уведомление с троттлингом 12 ч и инструкцией.
- **Уведомления** — через существующий токен бота (`~/.hermes/video-clipper-bot.token`,
  chat 370180073) и SOCKS-прокси netgate; `sendMessage` не конфликтует с его getUpdates.
- **Качество по проектам** — `quality.json` как единый intent; `quality set` пишет значение
  в конфиг проекта: video-clipper → `default_resolution`, download-video-from-youtube →
  `default_resolution`, video-translator → `download.video_max_height` (ключ добавлен в
  DEFAULTS переводчика), video-transcriber — только аудио.
  Профили: clipper 720 (секции 360), translator 1080, download-video-from-youtube 720,
  transcriber audio.
- **Находка по cookies**: в рабочем файле нет залогиненных cookies — `LOGIN_INFO`, `SAPISID`,
  `__Secure-1PSID`, `HSID`, `SSID` отсутствуют (есть только `__Secure-3PSID`/`*PSIDTS`).
  Это анонимный набор: refresh не сделает его залогиненным, а YouTube на анонимов чаще шлёт
  bot-check. `cookies check`/`tick` теперь об этом говорят прямо.

## Как пользоваться

```bash
mediafetch cookies check                 # сроки, вход, ближайшее протухание
mediafetch cookies refresh               # запрос через yt-dlp + слияние токенов
mediafetch cookies import ~/youtube_cookies.txt
mediafetch cookies tick                  # то, что делает таймер
mediafetch cookies status
mediafetch quality list
mediafetch quality set video-translator video=1080
mediafetch quality apply
mediafetch install-timer --hours 6
```

## Дальше

- `fetch` (лестница клиентов, окна/секции, классификация ошибок) — вынести из video-clipper.
- Общий кэш `~/media-cache/<video-id>/` и семафор загрузок.
- Перевод конфигов проектов на `Quality` API/`proxy.env`.
