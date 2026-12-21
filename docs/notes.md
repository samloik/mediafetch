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

## Загрузка (шаг 1)

- `ladder.py` — `YT_CLIENTS` (visionos, web_embedded, tv_samsung, mweb, android_vr),
  `supported_clients()` (фильтр по `INNERTUBE_CLIENTS`), `SECTION_CLIENTS` (mweb,
  web_embedded, android_vr), `STREAM_CLIENTS` (mweb, android_vr), `client_plan(url, opts)`
  (лестницы: анонимная → с cookies только после бот-чека; у клиента формат → None),
  классификация (`is_bot_check`, `is_terminal`, `is_format_error`, `is_refusal`,
  `short_reason`), `Refused(reasons, last)` и `describe_refusal`, `friendly`.
- `opts.py` — `base_opts` (прокси из cfg, cookiefile если файл есть, `ejs:github`,
  retries 2/fragment 2/extractor 0, socket_timeout 20, merge mp4, restrictfilenames),
  `ytdlp_extract` (import yt_dlp внутри — тесты подменяют `yt_dlp.YoutubeDL`).
- `probe.py` — `probe_media` (duration/width/height/has_*), `first_time` (start_time).
- `httpproxy.py` — `HttpBridge` (CONNECT → SOCKS5).
- `stream.py` — `stream_info` (прямая ссылка CDN, кэш 10 мин в памяти и `state_dir/cache/streams.json`
  по ключу `yt:<id>`), `download_window` (ffmpeg -copyts -ss/-to -c copy, offset по first_time).
- `fetch.py` — `fetch(url, want, project, quality, start, end, out_dir, progress, cfg, keep)`:
  качество из `quality.json`; аудио bestaudio; видео по `format_selector`; участок видео —
  окно → fallback секции 360p; участок аудио — секции → fallback полная загрузка;
  shortfall > 1.5 с — ошибка; замок на источник; `_DOWNLOADED` для полных загрузок.
- Пилот `video-transcriber`: `source.py` оставил только локальные файлы/WAV и обёртку
  `download()` → `mediafetch.fetch(want="audio", project="video-transcriber")`; имена
  `YT_CLIENTS/client_plan/supported_clients/is_bot_check/_friendly` реэкспортированы — тесты
  (61, unittest) прошли без изменений. pyproject: dependence `mediafetch @ git+…@269ab9a`.

**Грабля (стоила двух зависаний по 3 минуты):** секции yt-dlp идут через ВНЕШНИЙ ffmpeg, а
yt-dlp сам выставляет `http_proxy` из `opts["proxy"]` (socks5h) и затирает мост → ffmpeg висит
на CONNECT. Лечится тем, что на время секции `opts["proxy"]` заменяется на адрес HttpBridge
(и env http_proxy тоже туда) — тогда yt-dlp и ffmpeg идут одним HTTP-путём. Проверять только
живьём: юнит-тесты с фейковым yt_dlp этого не видят.

## Дальше

- Перевести на fetch: `download-video-from-youtube`, `video-translator`, затем `video-clipper`
  (preview/кадры остаются в клиппере).
- Общий кэш `~/media-cache/<video-id>/` и семафор загрузок (2 одновременно).
- Выровнять yt-dlp в venv остальных проектов (translator 2026.10.26, download 2026.10.21).
- Перевод конфигов на `proxy.env`.
