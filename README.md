<p align="center">
  <img src="assets/logo.png" width="160" alt="toonbi logo">
</p>

<h1 align="center">toonbi <code>wt</code></h1>

<p align="center">Naver Webtoon in the terminal: sharp braille posters, a chapter browser, and a resumable downloader.</p>

## What it is

`toonbi` is a Naver Webtoon client that runs entirely in your terminal. It is
one Python package with two front ends:

- a **CLI** (`wt search`, `wt episodes`, `wt download`, …) for scripting and
  quick lookups,
- a **TUI** (`wt tui`) for browsing titles and chapters with posters and
  thumbnails next to the list.

What it does:

- **Search and browse** — search by title, browse the weekday schedule, genres,
  and completed series.
- **Draw posters in the terminal** — titles and chapters render as ANSI art.
  Posters use braille dots (2×4 samples per character cell), which keeps them
  sharp instead of looking like a stretched thumbnail. Half-blocks are used
  only for very small thumbnails.
- **List chapters** — chapter number, subtitle, date, rating, and state, with
  thumbnails.
- **Download chapters** — as an image folder, CBZ, or PDF, with per-image
  parallelism, resume, atomic writes, and a `manifest.json` per title.
- **Show real progress** — a spinner with elapsed time runs whenever something
  is actually loading, in both the CLI and the TUI.

Free chapters are downloaded; paid/locked chapters are skipped and reported.

---

## Install

Requires Python 3.9+ and a terminal with colour.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/wt --help
```

Or with pipx:

```bash
pipx install --editable .
```

After that the command is `wt` (or `python -m toonbi` if you prefer not to use
the entry point).

---

## Quick start

```bash
wt tui                            # interactive browser
wt search "신의 탑"                # find a title
wt info 183559                    # title card with poster
wt episodes 183559 --limit 20     # 20 newest chapters with thumbnails
wt download 183559 --eps 1-10     # download chapters 1–10 into out/183559/
```

---

## Commands

| Command | What it does |
| --- | --- |
| `wt search <query>` | search titles (10 results by default) |
| `wt list` | weekday schedule |
| `wt info <ref>` | title card with poster |
| `wt episodes <ref>` | chapter list with thumbnails |
| `wt episode <ref> <no>` | one chapter, with image previews |
| `wt images <ref> <no>` | raw image URLs, one per line |
| `wt download <ref>` | download chapters |
| `wt verify <title_id>` | verify local downloads offline; optionally repair folder pages |
| `wt tui` | interactive UI |
| `wt open <ref> [no]` | open in the browser |
| `wt config` | show or change defaults |
| `wt cache` | show size or clear the cache |
| `wt doctor` | diagnose anonymous Naver API and image CDN access |

Aliases: `s` (search), `ls` (list), `i` (info), `ep` (episodes), `dl` (download).

### Global flags

Accepted by every command, before or after the subcommand:

| Flag | Meaning |
| --- | --- |
| `--no-color` | disable colour |
| `--no-image` | do not render posters/thumbnails |
| `--image-mode auto\|truecolor\|256\|none` | force a colour mode |
| `--image-style auto\|braille\|blocks` | force a glyph style |
| `--thumb-width N` | thumbnail width in characters |
| `--json` | machine-readable output |
| `--cookie STR` | Naver cookie for this run |
| `--no-cache` | bypass the API cache |
| `-v`, `--verbose` | log requests to stderr |

### search

```bash
wt search "신의 탑"                # webtoon section only
wt search "tower" --kind all       # webtoon + challenge + nbooks
wt search "신의 탑" --limit 25
wt search "신의 탑" --json
```

`--kind webtoon` (default) uses Naver's webtoon search index, which matches
Korean titles. Use `--kind all` to include challenge and nbooks sections.

### list

```bash
wt list                            # today, first 25 titles
wt list --day mon                  # Monday
wt list --day senin --all          # Indonesian aliases work too
wt list --genre fantasy --page 2
wt list --genre romance --sort rating
wt list --finished                 # completed series
```

- `--day`: `mon tue wed thu fri sat sun` (aliases: `monday`, `senin`, …).
- `--genre`: `romance fantasy action daily thriller comedy historical drama
  emotion sports`.
- `--sort`: `default rating title eps`.
- `--limit N` (default 25) and `--all` for the whole page.

### info

```bash
wt info 183559                     # poster 24 columns wide
wt info 183559 --poster-width 40
wt info 183559 --episodes 5        # also list the 5 newest chapters
```

The card shows title, author, rating, favourites, age rating, status, schedule,
tags, synopsis, and URL. Chapter count and rating come from the chapter list, so
they are current even when the info endpoint is not.

### episodes

```bash
wt episodes 183559                 # 30 newest chapters
wt episodes 183559 --page 2        # next 30 further back
wt episodes 183559 --all           # every chapter
wt episodes 183559 --asc           # oldest first
wt episodes 183559 --thumb-width 6
```

### episode

```bash
wt episode 183559 654              # info + first 3 images
wt episode 183559 654 --preview 6 --preview-width 30
```

Paid or login-gated chapters are reported as such instead of failing with an
empty table.

### images

```bash
wt images 183559 654               # one URL per line
wt images 183559 654 --json        # {titleId, no, count, images}
```

### download

```bash
wt download 183559 --eps 1-10
wt download 183559 --from 100 --to 120
wt download "신의 탑" --latest 3
wt download 183559 --eps 1-5 --format cbz
wt download 183559 --eps 1-5 --format pdf --out ~/comics
wt download 183559 --latest 5 --dry-run      # plan only
wt download 183559 --latest 5 --overwrite    # re-download
```

| Flag | Meaning |
| --- | --- |
| `--eps 1-10,15` | chapter numbers |
| `--from N` / `--to N` | chapter range |
| `--latest N` | newest N chapters |
| `--format folder\|cbz\|pdf` | output shape (default `folder`) |
| `--out DIR` | destination (default: config or `out`) |
| `--workers N` | parallel image downloads (default: config or 8) |
| `--overwrite` | re-download existing chapters |
| `--dry-run` | print the plan and stop |

Paid chapters are skipped, existing chapters are skipped unless `--overwrite`,
and the exit code is 1 if any chapter failed.

### verify

```bash
wt verify 183559
wt verify 183559 --out ~/comics
```

Use a positive numeric title ID. `--out` overrides the configured `out`;
without either, the command uses `out` relative to the working directory.
By default, it reads `<title_id>/manifest.json` and checks the chapters recorded
there without contacting Naver, extracting archives, or modifying the collection.

For folders and CBZs, `wt verify` checks the numbered image sequence, page
count, and whether Pillow can decode JPEG, PNG, GIF, WebP, and BMP pages.
It also checks CBZ member CRCs. Missing chapters or pages, including an empty
but valid ZIP, and page-count mismatches are `incomplete`. Unreadable
images or archives, unsafe file types, and data above verification limits
are `corrupt` (not verified). TIFF and AVIF pages are recognized by their
headers (even when named `.jpg`) but not decoded. Chapters containing them are
`unsupported` unless another problem is found first. PDF contents are also
`unsupported`; inspect them separately. Fix the reported issue or re-download
the affected chapter with `wt download <title_id> --eps <chapter> --overwrite`
if appropriate.

Exit status is `0` only when at least one chapter was checked and every
manifest entry is `OK`; `1` means a problem prevented verification, including
a missing, empty, or invalid manifest; `2` means invalid command arguments.

Chapters absent from the manifest are not checked. The manifest has no trusted
digests, so this check cannot detect substitutions or damage that still
decodes successfully. Entries must use the downloader's layout. Links inside
the collection are rejected; run verification after downloads or edits finish.

#### Restore missing folder pages

```bash
wt verify 183559 --repair --out ~/comics           # review and approve the plan
wt verify 183559 --repair --dry-run --out ~/comics # plan only, offline
wt verify 183559 --repair --yes --out ~/comics     # approve without a prompt
```

Repair lists the chapter and each eligible missing page before making requests
or writing files. It lists each page by number until its extension can be checked
against the viewer. Repair reports existing corrupt pages but never downloads or
overwrites them: an atomic rename alone cannot guarantee that a concurrent edit
is preserved. A corrupt page left in the collection still causes exit `1`.
Without `--yes`, repair requires an interactive `y` or `yes`; declining, EOF,
and noninteractive input make no changes. `--dry-run` and `--yes` require
`--repair` and cannot be used together.

After approval, repair checks the anonymous Naver viewer for each affected
chapter. It requires a complete sequence of `content_image_*` IDs in viewer
order, checks the page count against the manifest, and matches the downloader's
numbered filenames against the folder. It stops on missing or ambiguous upstream
data, denied access, or redirects. It never uses login cookies or fetches
existing page images. The manifest does not record page URLs or digests, so
repair cannot detect upstream substitutions that preserve IDs, count and filenames.

Only pages in an existing, manifest-listed folder are eligible. Repair skips
CBZ, PDF, and folders with unsupported or unrecognized image data, unsafe paths
or links, extra or duplicate entries, or an ambiguous viewer mapping. Writes
require directory-relative, no-follow file operations and hard links (tested on
Linux); platforms without these operations can still use `--dry-run`. Use an
output path without symlinks or `..` components. Wait for downloads and other
collection edits to finish before running repair.

Repair validates all fetched pages in a chapter before publishing any of them.
It publishes each page atomically only if its destination name is still absent.
It never rewrites existing files or the manifest and reports remaining problems.
If a filesystem error interrupts publishing, earlier restored pages in the same
chapter may already be in place.
Exit `0` means all manifest chapters passed; `1` means repair failed or problems
remain (including dry-run plans with issues or declined repairs); `2` means
invalid arguments. An interrupt exits `130`.

### open

```bash
wt open 183559            # title page
wt open 183559 654        # chapter page
```

### config

```bash
wt config                                  # show current values
wt config --out ~/comics --workers 12
wt config --set-image-mode 256             # auto|truecolor|256|none
wt config --set-image-style braille        # auto|braille|blocks
wt config --set-cookie "NID_AUT=...; NID_SES=..."
wt config --unset-cookie
```

### cache

```bash
wt cache path      # cache directory
wt cache size      # size in MiB
wt cache clear     # delete cached responses
```

### tui

```bash
wt tui
wt tui --out ~/comics --workers 12
wt tui --no-image                # save bandwidth
```

`wt tui` needs an interactive terminal; piping it fails with
`tui needs an interactive terminal`. The TUI always saves chapters as image
folders (`--format` is CLI-only), using the `out` and `workers` values from the
flags or config.

### doctor

Run `wt doctor` when a browse, chapter, or download request fails. It prints
one line per stage with the hostname, result category, and HTTP status when
available. Failed checks also suggest a next step: check DNS resolution, check
the system clock and trusted CA certificates, check the connection and retry,
or wait after an HTTP `429`. For other failures, check your connection or
proxy settings, or share the diagnostic summary. A blocked check points to the
failed stage that prevented it from running. You can share this output: it
contains no request URLs, response bodies, cookies, or proxy credentials.
Exit status is `0` only if all checks pass, `1` if any check fails or is
blocked, and `2` for invalid arguments.

Doctor checks title metadata and the free episode page for the fixed sample
`183559/1`. It checks the episode page even if the metadata API fails. The
first episode image is checked on `image-comic.pstatic.net` using only its
first 32 bytes; if the page supplies no image URL, the CDN check is reported
as blocked. Doctor uses at most one HTTPS request per stage, a five-second
deadline per stage, and a 1 MiB limit for metadata and page bodies. It uses
normal TLS verification and system proxy settings and does not follow
redirects. It does not read toonbi configuration or its cache, send Naver
cookies, or save images. It takes no target URL.

The check covers that one public sample at the time it runs. It does not check
account access, other episodes or CDN hosts, or whether a full download can
finish. An HTTP `429` indicates rate limiting, not a request to log in.

---

## TUI keys

Layout: title table on the left, poster and metadata on the right. The right
panel is hidden automatically below 90 columns.

Press `F2` to open the last network failure. Select the text and press `Ctrl+C`
to copy it, or `Esc` to close. The details show the operation, stage, hostname,
and failure category without URLs or raw errors. If terminal clipboard support
is unavailable, run `wt doctor` for plain-text diagnostics.

### Title list

| Key | Action |
| --- | --- |
| `1` / `2` / `3` | daily / genre / finished |
| `[` / `]` | previous / next day (daily) or genre (genre) |
| `/` | focus the search box; `Enter` searches, `Esc` leaves it |
| `↑` / `↓` | move through titles (poster follows) |
| `Enter` | open the chapter list (footer: `⏎ Chapters`) |
| `p` | large poster, scrollable |
| `o` | open the title in the browser |
| `r` | reload |
| `q` | quit |

### Chapter list

| Key | Action |
| --- | --- |
| `↑` / `↓` | move through chapters (thumbnail follows) |
| `d` | download the highlighted chapter |
| `a` | download **all** free chapters (asks for confirmation) |
| `p` | large chapter thumbnail |
| `o` | open the chapter in the browser |
| `r` | reload |
| `Esc` / `b` | back |

### Poster and zoom

The side poster is 36 characters wide (braille). `p` renders the poster as wide
as the terminal allows, up to 240 columns and up to the source resolution, then
lets you scroll it. In the zoom screen, `o` opens the original image in the
browser.

---

## How it works

### Talking to Naver

The client uses Naver's own web endpoints through `urllib` — no browser, no
headless Chrome:

| Data | Endpoint |
| --- | --- |
| Search (webtoon) | `/api/search/webtoon?keyword=…&page=N` |
| Search (all sections) | `/api/search/all?keyword=…` |
| Weekday schedule | `/api/webtoon/titlelist/weekday?week=mon` |
| Genre list | `/api/webtoon/titlelist/genre?genre=FANTASY&page=N` |
| Completed list | `/api/webtoon/titlelist/finished?page=N` |
| Title card | `/api/article/list/info?titleId=…` |
| Chapter list | `/api/article/list?titleId=…&page=N` |
| Chapter images | `comic.naver.com/webtoon/detail?titleId=…&no=…` (HTML) |

Chapter image URLs are scraped from the detail page: the parser takes
`<img … alt="comic content">` elements (both `src` and `data-src`), drops ad and
placeholder URLs, and keeps the order. If the page redirects away from
`/webtoon/detail`, the chapter is paid or requires login; the client maps that
to a clear message instead of an empty download.

Requests send a desktop user agent, accept gzip, and retry failed attempts
(3 attempts total) with exponential backoff on timeouts, `408`, `429`, and
`5xx`. A `404` becomes "not found", and `401`/`403` becomes "access denied …
may require a login cookie". After a successful request the client sleeps
250 ms, and each request has a 30-second timeout.

A `ref` argument (`titleId`, a Naver URL containing `titleId=`, or a title name)
is resolved once: URLs and digits are used directly; a name goes through search,
where an exact title match wins and otherwise the first result is used.

### Caching

Responses are cached on disk under `~/.cache/toonbi` (or `$XDG_CACHE_HOME`).
Each entry is two files named after `sha256(url + auth-flag)`:

- `<hash>.bin` — the response body,
- `<hash>.json` — timestamp and size.

Metadata lives for 10 minutes; poster and thumbnail images for 24 hours. Chapter
detail pages are fetched fresh every time, so a chapter that becomes free is not
masked by an old cache entry. The auth flag is part of the key, so responses
fetched with a cookie never leak into anonymous runs. Writes are atomic
(`<hash>.tmp` → rename), and a corrupt or unreadable entry is treated as a miss.

### Drawing posters

Posters are rendered with Pillow, then converted to ANSI:

1. Decode the image and resize it to the target character grid.
2. **Braille mode** — the image is resized to `width × 2` by `height × 4`, so
   every character cell holds 8 samples. Per cell the renderer takes the
   luminance range:
   - if the range is flat (< 10), the cell is painted as one solid background
     colour and a space,
   - otherwise the midpoint becomes a threshold, "on" dots are OR-ed into a
     braille codepoint (`U+2800` + bits), the foreground is the average of the
     "on" pixels and the background the average of the "off" pixels.

   That is 4× the detail of half-blocks at the same width, which is why posters
   stop looking like low-res thumbnails.
3. **Half-block mode** — the image is resized to `width × (height × 2)` and each
   cell prints `▀` with the top sample as foreground and the bottom as
   background.
4. Colours are emitted as truecolor (`38;2;…`) when the terminal supports it,
   otherwise as the nearest xterm-256 colour. The 256-colour lookup uses the
   6×6×6 cube plus the 24-step grey ramp, cached on a 6-bit RGB bucket so
   repeated pixels are cheap.
5. A light unsharp pass is applied when the source is downscaled, so edges stay
   readable at small sizes.

`auto` style picks braille for anything 16 characters wide or more and
half-blocks below that. `auto` colour mode picks truecolor when stdout is a TTY
and `COLORTERM`/`TERM_PROGRAM` says so, 256 colours otherwise, and no images at
all when stdout is not a TTY.

### Downloading chapters

One chapter is downloaded like this:

1. Paid chapters (`charge`) are skipped before any request is made.
2. The detail page is parsed into an ordered list of image URLs.
3. Images are fetched in parallel with a thread pool (`--workers`, default 8).
   Each image is written to `<name>.part` and then renamed, so a half-written
   file is never mistaken for a finished one.
4. For `folder`, the chapter directory is kept and a second run resumes: only
   missing or empty files are fetched. If every expected file exists, the
   chapter is reported as `exists`.
5. For `cbz`/`pdf`, images are downloaded into a temporary directory, packed,
   and moved into place (`ZIP_STORED` for CBZ, Pillow's PDF writer at 100 dpi
   for PDF).
6. After each chapter, `manifest.json` is rewritten atomically with the chapter
   number, subtitle, date, rating, format, relative path, image count, and size.

Batch downloads run chapters sequentially and images in parallel, which keeps
Naver requests polite while still using the connection well. Paid chapters and
chapters already on disk are skipped. The CLI exits with code 1 if any chapter
failed; the TUI reports the same counts in its status line.

### The TUI and its loading indicators

The TUI is built with Textual. Everything that touches the network runs in
worker threads; the UI thread never blocks. Loads that supersede each other
(list, chapter list, thumbnails, poster) run in exclusive worker groups, so
moving the cursor quickly cancels the previous request instead of queueing it.
Poster loads also carry a sequence number, so a slow response for an old row
cannot overwrite the poster for the current one.

The `Loading` widget is a small state machine shared by every status line:

- 10 braille spinner frames, ticking every 120 ms,
- elapsed seconds,
- `start(label)` while working, `show(text)` for the idle summary or an error,
- `set_label()` when the label changes without restarting the timer.

Status lines look like this while working:

```
⠹ loading daily · THU  1.2s
⠼ loading 신의 탑 chapters  3.4s
⠸ loading poster · 천마육성  0.3s
⠼ downloading 12/653 · #642  18.7s
```

and like this when done:

```
118 title(s) · daily · THU
653 chapter(s) loaded
batch finished: downloaded 640, exists 13
```

Errors use the same line, in red, e.g.
`access denied (401); this title may require a login cookie`.

---

## Posters and colours

| Style | Samples per cell | Used for |
| --- | --- | --- |
| `braille` (`⠿`) | 2×4 dots | posters, zoom |
| `blocks` (`▀`) | 1×2 pixels | very small thumbnails |

```bash
wt info 183559                          # auto: braille
wt info 183559 --image-style blocks     # force half-blocks
wt search "신의 탑" --thumb-width 6     # 6-column thumbnails
wt info 183559 --no-image               # no images at all
```

Colour modes:

- `auto` (default) — truecolor when the terminal reports it (`COLORTERM`,
  iTerm2, WezTerm, VS Code, Ghostty), 256 colours otherwise.
- `truecolor`, `256`, `none` — force one.
- In `auto`, images are disabled when stdout is not a TTY. With `256` or
  `truecolor` they still render when piped, e.g.
  `wt search "신의 탑" --image-mode 256 | less -R`.

Terminal notes:

- Terminal.app only supports 256 colours, so poster gradients are coarser than
  in iTerm2/WezTerm/Ghostty/VS Code.
- A monospace font with normal cell height (JetBrains Mono, SF Mono) keeps
  braille dots tight. Large line-height makes the dots look spaced out.

---

## Configuration

Stored in `~/.config/toonbi/config.json` (or `$XDG_CONFIG_HOME`):

| Key | Default |
| --- | --- |
| `out` | `out` |
| `workers` | `8` |
| `image_mode` | `auto` |
| `image_style` | `auto` |
| `thumb_width` | `8` |
| `cookie` | *(empty)* |

Chapter thumbnails use at least 12 columns unless `--thumb-width` is passed
explicitly; the default of 8 applies to title thumbnails in `search` and `list`.

Priority: **CLI flag** > **environment** (`TOONBI_COOKIE`) > **config**. For the
other keys: **CLI flag** > **config** > built-in default.

---

## Adult titles

Titles marked 19+ need a logged-in Naver cookie:

```bash
wt config --set-cookie "NID_AUT=...; NID_SES=..."
# or for one run:
wt --cookie "NID_AUT=...; NID_SES=..." info 776255
```

Without a cookie the chapter endpoint answers `401` and the CLI/TUI show
`access denied (401); this title may require a login cookie`.

The cookie is stored as plain text in the config file and is attached to the
requests the client makes (Naver pages and the Naver image CDN). Cached
responses are keyed by whether a cookie was used, so anonymous runs never read
authenticated responses.

---

## Output layout

```text
out/<titleId>/
  manifest.json                # title, author, chapters, formats, sizes
  0001/001.jpg 002.jpg ...     # --format folder (default)
  0002.cbz                     # --format cbz
  0003.pdf                     # --format pdf
```

- Chapter folders and files use the 4-digit chapter number.
- `manifest.json` is rewritten after every chapter, so an interrupted batch can
  be resumed safely.
- Image files are written as `.part` and renamed, so a partial file is never
  counted as complete.
- `--format folder` skips images that already exist (resume per file).
- `cbz`/`pdf` are built in a temporary directory and moved into place only when
  packing succeeds.

---

## JSON output

`search`, `list`, `info`, `episodes`, `episode`, `images`, and `download` accept
`--json`:

```bash
wt search "신의 탑" --json | jq '.[0] | {title_id, title, rating}'
wt episodes 183559 --limit 5 --json
wt episode 183559 654 --json      # includes the image URL list
wt download 183559 --eps 1 --json # per-chapter status and counts
```

`config` and `cache` print human-readable output only.

---

## Troubleshooting

**The poster looks blurry.** A terminal only has character cells, so the 36-column
side panel is inherently limited. Press `p` to render at terminal width, or `o`
to open the original image. Use a truecolor terminal for smoother gradients.

**Braille dots look spaced out.** Your terminal font has a large line-height.
Switch to JetBrains Mono / SF Mono or reduce the line-height.

**`access denied (401)`.** The title is 19+; set a cookie with
`wt config --set-cookie`.

**`tui needs an interactive terminal`.** `wt tui` cannot be piped; run it
directly in a terminal.

**`wt` not found.** Activate the venv (`.venv/bin/wt`) or install with pipx.

**A chapter says "paid/locked".** The account cannot read it without buying or
renting it on Naver; the client does not bypass that.

---

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v                 # 33 unit tests
WEBTOON_LIVE=1 .venv/bin/python -m unittest tests.test_live -v    # +3 live tests
```

Unit tests never touch the network (HTTP is faked). Live tests call Naver for
real and only run when `WEBTOON_LIVE=1`.

---

## Notes

This is a personal tool: it reads free chapters and downloads chapters your
account can access. Paid chapters are never downloaded. Respect Naver's Terms of
Service and the authors' copyright.
