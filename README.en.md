<div align="center">

# tg-picker

**A Telegram photo/video picker for "Restrict Saving Content" — browse a thumbnail wall, save only what you pick.**

![Windows 10/11](https://img.shields.io/badge/Windows-10%2F11-0078D6?logo=windows&logoColor=white)
![Linux x64](https://img.shields.io/badge/Linux-x64-FCC624?logo=linux&logoColor=black)

![release](https://img.shields.io/github/v/release/yunyiss/tg-picker?label=release&color=success)
![license](https://img.shields.io/github/license/yunyiss/tg-picker?label=license&color=blue)
![python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)

[Quick start](#quick-start) · [Download](https://github.com/yunyiss/tg-picker/releases) · [Changelog](CHANGELOG.md) ·
[Contributing](DEVELOPMENT.en.md) · [中文](README.md)

</div>

Telegram groups and channels can enable **"Restrict Saving Content"**. When it is on,
the official clients hide the save and forward buttons, so photos and videos can be
viewed but not stored.

This tool offers **two** ways to get the content out. Both share the same workflow:
**browse a wall of thumbnails → pick what you want → save only the selected items**,
so you never have to export an entire chat.

| Mode | How it works | Data source | Credentials |
|---|---|---|---|
| **① Local cache mode** | Decrypts media already cached on this machine | Telegram `tdata` cache | **Not required** |
| **② API mode** | Downloads directly through your account API | Telegram servers | `api_id` / `api_hash` |

> Both modes share one launcher: double-click `run.cmd`, pick a mode on the
> **mode-selection screen**, then enter that mode's flow.

> ### Why do these work?
> Telegram's protocol treats the two operations separately: the server **hard-refuses
> forwarding** (error `CHAT_FORWARDS_RESTRICTED`), but for saving it only **asks the
> client to restrain itself** (the protocol wording is *should*). In other words, **the
> media bytes already reach your device in full** — the official client merely chooses
> to hide the save button.
>
> Neither method forwards anything, so neither triggers a server-side refusal:
> - **①** decrypts the encrypted cache already written to disk (no server was broken
>   into; local files are simply restored)
> - **②** reads messages and downloads with your own account (equivalent to what you
>   can do in the client yourself)

---

## Quick start

```cmd
git clone https://github.com/yunyiss/tg-picker.git
cd tg-picker
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Then double-click **`run.cmd`** and pick a mode on the selection screen:

| I want to… | Pick mode | Notes |
|---|---|---|
| Pick images I have **already viewed** in Telegram | **Local cache mode** | Auto-detects `tdata` on first run, or pick it manually; **no login of any kind** |
| Pick content that was **never cached** (older messages, etc.) | **API mode** | Requires `api_id` / `api_hash` first (see section 3) |

> **Requirements**: Python 3.11+ (tested on 3.13); a desktop environment with Tk
> (bundled with the official Windows installer).
>
> **Prebuilt packages**: Windows `tg-picker-<version>-win64.zip`, Linux
> `tg-picker-<version>-linux-x64.zip`; unzip and run `tg-picker.exe` / `tg-picker`.

---

## 1. Environment and dependencies

| Dependency | Purpose | Installed size |
|---|---|---|
| `Pillow` | Decode/scale images, GUI display | ~15 MB |
| `pycryptodome` | AES decryption of the `tdata` cache | ~7 MB |
| `argon2-cffi` | Telegram 7.3.1 local passcode (KD2 / Argon2id) | ~1 MB |
| `imageio-ffmpeg` | First-frame extraction when running from source (bundles a static ffmpeg) | ~84 MB |
| `telethon` | Only needed by the online picker (method ②) | ~13 MB |
| `PySocks` / `python-socks` | Optional proxy support in API mode (socks5 / http) | <1 MB |

```cmd
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

> `imageio-ffmpeg` is only used when running **from source**; release packages use the
> bundled trimmed ffmpeg (~5 MB) and exclude `imageio-ffmpeg`, so downloads are much
> smaller than the sum above (see DEVELOPMENT section 7). If you only use local cache
> mode (method ①), you can drop `telethon` and save about 13 MB. The unified launcher
> imports **lazily**: local cache mode never pulls in `telethon`, and API mode never
> pulls in the tdata decryption chain.

---

## 2. Local cache mode (recommended)

Reads **Telegram Desktop's cache directly**. Open it and you immediately see the photos
and videos you have viewed in Telegram; only the ones you pick are saved — no need to
bulk-export with another tool first.

### Usage

1. Double-click **`run.cmd`** and click **"Local cache mode"** on the selection screen
2. Confirm the `tdata folder` (the official install location and common portable
   locations are probed automatically; you can also click **Browse**); if you set a
   Telegram **passcode**, enter it (the new 7.3.1 passcode format is supported; wrong passcode
   and unsupported formats are reported separately)
3. The sidebar groups tasks into **Source / Filter & sort / Advanced settings**:
   - **Source**: `tdata folder`, **passcode**, **Start scan / Rescan**
   - **Filter & sort**: **Save content** (All / Images / Videos) and **Sort**
     (date / size / source)
   - **Advanced settings** (collapsed by default; click **Show options**):
     - **Output types** — all 9 formats are checked by default (mp4 / webm / avi / mkv / mov /
       jpg / png / gif / webp). The **Select all** box toggles them all at once and turns to
       the **partial** state when only some are checked; unchecked formats are **never
       scanned** (no decryption, no thumbnails, not in this run's results) — scan jpg only
       and only jpg comes out. Index records and thumbnails already known for other formats
       are **kept**, so switching back to All never re-scans (still sub-second)
     - **Performance** (Conservative 1 thread / Balanced recommended / Turbo all cores) sets
       the **concurrency for both the scan and the thumbnails** and is auto-matched to this
       machine's hardware on launch (low-spec devices are clamped so it never over-threads);
       a cold scan measured 12.6s → 4.8s
     - **Split by date** — store files in date-based subfolders
     - **Name template** — customize output file names with `{stem}` `{date}` `{time}`
       `{datetime}` `{msg_id}` `{kind}` `{size}`; empty = default name, extension is appended
     - **Skip previously saved files** (on by default) — checks item identity and content
       before saving and asks whether to skip duplicates
     - **Clear cache** — reclaim the index and thumbnail disk space
4. Click **Start scan** — nothing is scanned automatically on launch (so it never
   decrypts everything on startup); about 5–13 seconds the first time (thumbnails are
   generated, depending on the gear and machine), then roughly 0.6–1.2 seconds on later
   launches (incremental index reuse)
5. Pick from the thumbnail wall:
   - **Click** to select (turns blue with a check); click again to deselect
   - **Shift + click** to select a range
   - **Double-click** (or press **Enter**) to open the **viewer**, then click **Save** there
     — a stray double-click no longer writes a file
   - **Arrow keys** move the focus, **Space** toggles selection, **Home/End** jump to the
     first/last item, **PgUp/PgDn** page, **Ctrl+S** saves the selection
   - **Ctrl+A** selects all current results / **Esc** clears the selection
   - **Filter expression** — type a combined condition in the command bar, e.g.
     `size>=10MB; kind=image; date>=2026-01-01; ext=jpg,png; name~keyword`;
     it stacks with the keyword search and save-content dropdown; empty = no filter
6. Choose the **Save to** folder (you can click **Open folder** to open it in the file
   manager — falling back to copying the path to the clipboard if that fails) → click
   **Save selected**. The save button is disabled while nothing is selected; **Cancel**
   only appears while a scan or save is running. Results are written to the **Show log**
   drawer; it opens automatically on failures or skips, and **View report** opens the
   report window on demand (it no longer pops up by itself).

### Safety boundaries

- **Read-only on `tdata`**: never modifies or deletes a single byte (verified: file
  modification times are unchanged before and after reading)
- **Nothing is written before you save**; saving only writes to the output folder you choose
- There is **no "move" option** in the UI, so the cache cannot be disturbed by accident
- The decryption core is a bundled copy of [tg-scoop](https://github.com/GarrettFynn/tg-scoop)
  (MIT); it has successfully decoded several thousand media items from a real local cache with 0 failures

### Tips

- The cache only holds media you have **viewed or played in full**; items you only
  glanced at may be incomplete and will show "No preview"
- To see the newest content, quit Telegram first and then click **Rescan**, so
  in-progress writes are not read
- If cache files grow or shrink, click **Rescan** (it discards the index and decrypts
  everything again)
- When the thumbnail cache grows too large, click **Clear cache**: it deletes only the
  thumbnails, index and frame temp files (and reports how much was freed); they are
  rebuilt automatically. **Your tdata and any media you saved are untouched.**

### Filtering, naming and dedupe

- **Filter expression**: separate clauses with semicolons or newlines; supported fields are
  `size>=10MB`, `date>=2026-01-01`, `kind=image,video`, `ext=jpg,png`, `name~keyword`.
  Sizes accept B / KB / MB / GB / TB; kinds accept image (photo is equivalent), video, file.
  Invalid expressions report the offending clause and keep the previous results.
- **Name template**: it only covers the part before the extension, which is appended
  automatically. Examples: `{date}_{stem}`, `tg_{datetime}_{msg_id}`, `{kind}_{date}_{size}`.
- **Save dedupe**: the index lives in `dedupe.json` under the data directory and checks both
  item identity and file SHA-256. Historical hits ask whether to skip (batch saves) or save
  another copy (single save from the viewer); skipped items are not written and appear as
  "Skipped" in the save report. Records verify that the output file still exists — **if you
  delete a saved image manually, saving it again writes it out** instead of being skipped
  forever. Deleting `dedupe.json` only loses the history and never touches files you already saved.

---

## 3. API mode (credentials required)

Browses thumbnails for a **group/channel** over the Telegram API and downloads your
picks. Useful for content that is **not in the cache** (very old messages, media you
never scrolled past in the client).

### Getting `api_id` / `api_hash` (one-time, free)

1. Open https://my.telegram.org and sign in with your phone number (the code arrives
   **inside the Telegram app**, not by SMS)
2. Go to **API development tools** → fill in App title / Short name (5–32 alphanumeric
   characters) → submit
3. Note down **api_id** (a number) and **api_hash** (a 32-character string)

> If submission returns `ERROR`: disable ad blockers or use a private window, set the
> URL to `https://example.com`, choose Desktop as the platform, and make sure the Short
> name is at least 5 alphanumeric characters before submitting again.

### Usage

1. Double-click `run.cmd` and click **"API mode"** on the selection screen; enter
   api_id / api_hash / phone (`+8613800000000` format) → **Sign in / Connect**.
   The proxy is optional and lives under **More settings**
2. After signing in, the account form collapses and the **Load** section appears;
   the account section keeps "Signed in: xxx" and a **Switch account** entry that
   reopens the form
3. Enter the code from the Telegram app in the **Code / password** row (two-step
   verification asks for the password as well)
4. Enter the group/channel (`@username`, a `t.me` link, an invite link, or a numeric ID)
   → **Load media**
5. Click to select; **double-click** (or press **Enter**) to open the viewer: the thumbnail
   appears first and the original is downloaded only after you click **Load original**;
   **Save** in the viewer saves the current item (with confirmation). You can also use
   **Save selected** at the bottom for a batch. The save button is disabled without a
   selection; **Cancel** only appears while loading or downloading
6. **Show log** in the command bar opens the drawer; drag its top handle to resize, and
   drag it all the way down to collapse. Results are written there; it opens automatically
   on failures or skips, and **View report** opens the report window on demand and allows retrying failures.

### Notes

- Private channels require your account to **already be a member**; invite links are
  followed automatically
- Gentle rate limiting and FloodWait retries are built in, but avoid pulling thousands
  of messages in a burst
- `tg_picker_session.session` is equivalent to your login credentials — **do not share it**;
  keep `api_hash` private too. The session file is a plaintext SQLite database managed by
  Telethon. In `config.json`, `api_hash` / phone number / proxy string are **encrypted with
  Windows DPAPI on Windows**: the ciphertext is bound to the current Windows account, so it
  cannot be decrypted after switching accounts or machines — just re-enter the credentials.
  `api_id` is not sensitive and stays plaintext. On POSIX both files get `0600` permissions
  (the session file is hardened at startup and after every successful sign-in).
  **`os.chmod` on Windows does not restrict other users**, so the session file still relies
  on the data directory's own ACL (e.g. choose the user directory, or restrict it to your
  account).

### Filtering, naming and dedupe

- The **Filter expression** in the command bar only filters **already loaded** items and
  never rescans the server; the syntax is the same as in cache mode.
- **Name template** and **Skip previously saved files** live under the **Save settings**
  section; a batch save asks before skipping historical duplicates, and a single save from
  the viewer also prompts.
- The dedupe index is shared by both modes (`dedupe.json`): item identity includes the
  source, while the content digest is checked across sources.

---

## 4. Media viewer and shortcuts (both modes)

Double-click a thumbnail (or focus a card and press **Enter**) to open the **media viewer**.
Confirm the full picture first, then decide whether to save — no more accidental writes.

- Images fit the window; scroll to zoom, drag to pan; `+` / `-` zoom, `0` fits,
  **double-click** toggles between fit and 100%
- Video covers and small images also fill the window; if the source is only around
  160 px, enlarging it will inevitably look soft. The bottom bar shows the actual pixel
  size, so you can tell whether the softness comes from a small source rather than from
  the viewer. In API mode, click **Load original** for a sharper version
- Within one run, loaded originals / sharper previews are cached (a few most recent
  images, evicted by memory footprint); reopening the same item does not decrypt or
  download it again
- The top bar shows the position and zoom percentage; **Save** saves the current item
  (still asks for confirmation) and reports success/failure inside the viewer
- Videos show a cover and a hint only (no inline playback); use **Save** when you need the file
- API mode shows the thumbnail first and downloads the original only when you click
  **Load original**:
  - 32 MB / 80-megapixel limit; larger images report "Original is too large"
  - Elapsed seconds are shown while loading; when the total size is known it shows the
    real percentage and downloaded / total; after 90 seconds it reports a timeout and
    lets you retry in place
  - A sharper medium preview loads automatically after opening; if it fails, the
    thumbnail stays
  - Closing the viewer or switching to another item cancels the in-flight original /
    preview download, so it does not keep using bandwidth in the background
- Photos are rotated according to their EXIF orientation

> Known limitations: fullscreen (F11) does not remember secondary-screen position or
> per-monitor DPI yet; videos are not played inline.

### Shortcuts

| Key | Thumbnail wall | Viewer |
|---|---|---|
| `←` / `→` / `↑` / `↓` | Move focus | Previous / next |
| `Space` | Toggle selection | — |
| `Enter` | Open viewer | Save current |
| `Ctrl+S` | Save selection | Save current |
| `PgUp` / `PgDn` | Page up / down | — |
| `Home` / `End` | First / last | First / last |
| `+` / `-` | — | Zoom in / out |
| `0` | — | Fit to window |
| Double-click | — | Fit / 100% |
| `F11` | — | Toggle fullscreen |
| `Esc` | Clear selection | Exit fullscreen / close viewer |
| `Ctrl+A` | Select all current results | — |

---

## 5. Data directory and runtime artifacts

**Runtime artifacts: written to the "data directory" (not tracked in version control)**:

On first run you choose where data is stored (delete that folder to clean everything up):

- **Portable** (recommended): a `data/` folder next to the program — deleting the program folder
  removes everything;
- **User directory**: Windows `%APPDATA%\tg-picker`, macOS `~/Library/Application Support/tg-picker`,
  Linux `~/.local/share/tg-picker` — config survives moving/upgrading the program.

| Path (inside the data directory) | Notes |
|---|---|
| `cache_thumbs/` | Thumbnail cache (safe to delete; rebuilt automatically) |
| `cache_index.json` | Cache index (deleting it forces a full re-decrypt) |
| `tmp_video/` | Temporary directory for video frame extraction (cleaned up automatically) |
| `cache_config.json` | Remembers the last paths and preferences |
| `dedupe.json` | Save-dedupe index (shared by both modes; safe to delete, only loses history) |
| `language.json` | Language preference (shared by both tools) |
| `logs/` | Startup and error log (written by the app when it runs without a console — check here first if a tool will not start) |
| `tg_picker_session.session`, `config.json` | Session and credentials for the online picker (**do not share**) |

> The choice is recorded in `app_location.json` next to the program; if the program folder is not
> writable, portable mode falls back to the user directory automatically.

---

## 6. Compliance

This tool only reads and saves content **you are entitled to access**, locally: it does
not break into servers, bypass Telegram's server-side restrictions, host content, or
perform any forwarding. The cache picker extracts only data **already cached on your own
disk**; the online picker uses your own account to read content you can already see.
Please follow the laws of your jurisdiction and the rules set by content owners.

---

## 7. Languages (i18n)

Both interfaces ship with **Chinese / English** support and **default to Chinese**.
A `中文 ｜ English` segmented button in the top-right corner switches the **entire
interface instantly** (buttons, labels, the sort dropdown, the status bar, and every
dialog update live) with no restart required.

### Where the preference is stored

The language preference lives in **`language.json`** inside the **data directory**
(see section 5; in portable mode that is the `data/` folder next to the program):

```json
{ "lang": "zh" }
```

It is **shared** by both tools — switch to English in the cache picker and the online
picker opens in English too. The file is local runtime configuration, is listed in
`.gitignore`, and is not committed; delete it to fall back to Chinese.

---

## 8. Developer documentation

For **developer-facing** content — layout, file-by-file notes, where the decryption core
comes from and its boundaries, the i18n implementation (resource-file format / adding a
language), testing, packaging and release, and code style — see
[DEVELOPMENT.en.md](DEVELOPMENT.en.md) (Chinese: [DEVELOPMENT.md](DEVELOPMENT.md)).

---

## 9. License

This project is released under the **MIT License** — see [LICENSE](LICENSE).

- The bundled decryption core `_vendor/tg_scoop/` comes from
  [GarrettFynn/tg-scoop](https://github.com/GarrettFynn/tg-scoop) (MIT); its copyright
  notice and license text are kept in `_vendor/tg_scoop/LICENSE`.
- [LICENSE](LICENSE) also contains third-party attribution and a disclaimer.
