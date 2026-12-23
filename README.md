# mediafetch

Общий слой скачивания медиа для проектов (`~/programs`). Владеет тем, что раньше было
размазано по четырём проектам: cookies YouTube, качество видео по проектам, дальше —
сама загрузка (лестница клиентов, окна/секции, общий кэш).

```
проекты: video-clipper · video-translator · video-transcriber · download-video-from-youtube
                     │  quality.json (какое качество кому)   cookies (один файл под flock)
                     ▼
              ~/.config/mediafetch/ ── cookies.json (статус) ── mediafetch-cookies.timer (каждые 6 ч)
```

## Что уже есть (v0.1)

- **`cookies`** — один владелец файла `~/.config/mediafetch/youtube_cookies.txt` (0600):
  - `mediafetch cookies check` — сколько cookies живы, есть ли вход (LOGIN_INFO/SAPISID),
    когда ближайший срок;
  - `mediafetch cookies refresh` — настоящий запрос метаданных через yt-dlp на копии файла
    (он обновляет короткоживущие токены), слияние обновлённых записей обратно по
    `(domain, path, name)` под `flock`, атомарная запись;
  - `mediafetch cookies import <файл>` — заменить экспортом из браузера (бэкап прежнего);
  - `mediafetch cookies tick` — то, что запускает таймер: подхватить свежий экспорт из
    `/media/sf_Shared-folder/youtube_cookies.txt` (общая папка VirtualBox, Windows → VM),
    обновить токены, записать статус `cookies.json`, при проблеме — уведомить в Telegram
    (с троттлингом и инструкцией);
  - `mediafetch cookies status|path`.
- **Таймер** — `mediafetch install-timer [--hours 6]`: user-юниты
  `mediafetch-cookies.{service,timer}` (при старте + каждые 6 часов).
- **Качество по проектам** — `~/.config/mediafetch/quality.json`:
  ```json
  {"projects": {
    "video-clipper":              {"video": 720, "section": 360, "audio": false},
    "video-translator":           {"video": 1080, "audio": false},
    "download-video-from-youtube": {"video": 720, "audio": false},
    "video-transcriber":          {"video": 0, "audio": true}
  }}
  ```
  `mediafetch quality list|get <проект>|set <проект> video=1080 [section=360] [audio=true]`
  — `set` сразу пишет значение в конфиг проекта (`default_resolution` у клиппера и
  download-video-from-youtube, `download.video_max_height` у переводчика);
  `mediafetch quality apply [проект]` — разложить все профили по конфигам.
  `mediafetch quality get` показывает готовую yt-dlp format-строку проекта.

## Быстрый старт

```bash
cd ~/programs/mediafetch
make setup && make check

.venv/bin/mediafetch init
.venv/bin/mediafetch cookies import ~/programs/download-video-from-youtube/youtube_cookies.txt
.venv/bin/mediafetch cookies check
.venv/bin/mediafetch cookies tick
.venv/bin/mediafetch quality list
.venv/bin/mediafetch install-timer --hours 6
```

## Каталоги

| путь | что |
|---|---|
| `src/mediafetch/cookies.py` | Netscape-разбор, `CookieJar` (flock), `merge`, `refresh`, `import_file`, `pickup_shared`, `tick` |
| `src/mediafetch/quality.py` | профили качества, `format_selector`, `apply_profile` — в конфиги проектов |
| `src/mediafetch/notify.py` | Telegram-уведомление о проблеме (токен существующего бота, SOCKS-прокси netgate) |
| `src/mediafetch/timer.py` | user-юниты `mediafetch-cookies.{service,timer}` |
| `src/mediafetch/config.py` | пути, прокси, общие проекты и куда писать качество |
| `src/mediafetch/cli.py` | CLI: `cookies`, `quality`, `install-timer` |

## Загрузка (v0.2)

- `mediafetch fetch URL [--want video|audio] [--project P] [--start S] [--end S] [--quality N] [--out DIR]`
  — скачать медиа. Качество берётся из профиля проекта (`quality.json`), `--quality` перекрывает.
  - `--want audio` → `bestaudio` (для транскрибации/перевода); с `--start/--end` — секциями
    yt-dlp, при сбое — полная загрузка.
  - `--want video` → формат под высоту проекта (mp4); с `--start/--end` — сначала быстрое
    окно (ffmpeg + Range по прямой ссылке CDN), при сбое — секции yt-dlp (360p).
  - лестница клиентов: анонимные (`visionos`, `web_embedded`, `tv_samsung`, `mweb`,
    `android_vr`), cookies — только после бот-чека; у клиента две формы: заказанный
    формат, затем «лучший доступный»; причины отказов собираются по клиентам.
  - один источник — один замок; полная загрузка при `keep=True` переиспользуется.
  - `mediafetch metadata URL` — название/длительность/id без скачивания.
  - `kinescope.io/<id>` (и подобные HLS-хостинги): видео и звук — отдельные m3u8, все сегменты
    куски одного fMP4 по `EXT-X-BYTERANGE`; `ffmpeg -ss` и `yt-dlp --download-sections` на
    смещении > 0 дают пустой файл. `hls.py` собирает окно сам: init + байтовые диапазоны
    нужных сегментов (одним Range на дорожку), затем склейка ffmpeg; `is_hls_only()` в
    `stream.py` включает этот путь, полная загрузка идёт через `format_selector` с запасным
    `bv*+ba` (звук в mp4, а не m4a). Полный ролик тоже идёт одним Range на дорожку
    (`full=True`): 33-минутный аудио 48 МБ — 16 с, видео 360p — 27 с (yt-dlp по
    фрагментам на этом же файле не укладывался в 10 минут).
  - `gitdiagram.com/<user>/<repo>/video`: у yt-dlp нет экстрактора — страница рисует
    видео в браузере. `explainer.py` сам просит сервер собрать MP4 (`POST /api/video/render`,
    SSE-прогресс), затем качает `GET /api/video/file?...&format=landscape&v=<createdAt>`
    (редирект на R2); `--start/--end` режется ffmpeg с перекодировкой, `--want audio` даёт m4a.
    Нужен `curl` в PATH (через него и SSE, и SOCKS5).
- Секции yt-dlp качает внешним ffmpeg, который SOCKS5 не умеет: на время участка
  поднимается `HttpBridge` (HTTP CONNECT → SOCKS5 netgate), его адрес получают и
  `opts.proxy` для yt-dlp, и `http_proxy` для ffmpeg.
- **Пилот:** `video-transcriber` переведён на `mediafetch.fetch(want="audio")` — своя
  лестница клиентов удалена, тесты (61) зелёные, живой участок 2–8 с скачался за 6.7 с.

## Что дальше

- Перевести `download-video-from-youtube`, `video-translator`, последним — `video-clipper`
  (preview/кадры остаются там).
- Общий кэш по video-id и семафор загрузок.
- Выровнять yt-dlp в venv остальных проектов (translator 2026.10.26, download 2026.10.21).

## Ограничения

- Залогиненные cookies автоматически из браузера не получить: браузер на Windows-хосте,
  а в VM только пустой профиль Firefox. Поэтому путь такой: экспорт расширением
  «Get cookies.txt LOCALLY» → файл `youtube_cookies.txt` в общую папку → таймер подхватит.
- `refresh` обновляет токены, но **не создаёт вход**: если в файле нет `LOGIN_INFO`/`SAPISID`,
  он честно скажет «cookies без входа».
