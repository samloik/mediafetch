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

## Что дальше

- `mediafetch fetch` — общая загрузка (лестница `YT_CLIENTS` + `INNERTUBE_CLIENTS`-фильтр,
  `remote_components: ejs:github`, классификация bot-check/unavailable, fast-окно через
  ffmpeg+Range, секции, кэш `streams.json`) и перевод на неё проектов.
- Общий кэш по video-id и семафор загрузок.

## Ограничения

- Залогиненные cookies автоматически из браузера не получить: браузер на Windows-хосте,
  а в VM только пустой профиль Firefox. Поэтому путь такой: экспорт расширением
  «Get cookies.txt LOCALLY» → файл `youtube_cookies.txt` в общую папку → таймер подхватит.
- `refresh` обновляет токены, но **не создаёт вход**: если в файле нет `LOGIN_INFO`/`SAPISID`,
  он честно скажет «cookies без входа».
