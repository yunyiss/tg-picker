# tg-picker — development documentation

> 🌐 Language / 语言: **English** | [中文](DEVELOPMENT.md)
>
> For user-facing documentation see [README.en.md](README.en.md). This document is for
> developers and maintainers: layout and files, the decryption core's boundaries, the
> i18n implementation, testing, and packaging/release.

---

## 1. Layout

```
tg-picker/
├─ run.cmd                        launcher (calls the root entry point)
├─ launcher.py                    thin root entry (→ tgp.ui.launcher)
├─ tgp/
│  ├─ paths.py                    resource roots (locales / _vendor / program dir)
│  ├─ app_paths.py                data-directory resolution (portable / user directory)
│  ├─ i18n.py                     translation core
│  ├─ ui_kit.py                   Tk-free shared helpers and geometry constants
│  ├─ core/
│  │  ├─ cache_source.py          cache decryption/index/thumbnails/saving
│  │  ├─ cache_service.py         cache service layer (scan/clean/config)
│  │  ├─ online_core.py           API core (Worker/Prompter/naming/proxy)
│  │  ├─ naming.py                output name template rendering
│  │  ├─ filters.py               filter-expression parsing and matching
│  │  ├─ dedupe.py                save-history index (identity + SHA-256)
│  │  ├─ save_report.py           save report (per-item status, only on issues)
│  │  ├─ secret_store.py          Windows DPAPI credential encryption
│  │  └─ tdata_passcode.py        Telegram 7.3.1 KD2 local-passcode support
│  └─ ui/
│     ├─ lang.py                  language mechanism (LangMixin)
│     ├─ style.py                 shared palette and ttk styles
│     ├─ icons.py                 shared line-icon drawing
│     ├─ dpi.py                   DPI scaling and default window geometry
│     ├─ shell.py                 workbench shell (top bar/sidebar/command bar/grid/actions)
│     ├─ widgets.py               PillButton / EmptyState
│     ├─ card_renderer.py         thumbnail card rendering
│     ├─ virtual_grid.py          Canvas virtualized thumbnail grid
│     ├─ viewer.py                shared media viewer
│     ├─ grid_focus.py            grid keyboard focus and key dispatch
│     ├─ image_cache.py           viewer original/preview LRU cache
│     ├─ log_drawer.py            shared log drawer (drag height, report display)
│     ├─ report_window.py         save-report window (failure retry)
│     ├─ firstrun.py              first-run data-location chooser
│     ├─ launcher.py              mode selection
│     ├─ cache_app.py             local cache mode GUI
│     └─ online_app.py            API mode GUI
├─ locales/                       language resources (zh.json / en.json)
├─ _vendor/tg_scoop/              decryption core (verbatim upstream copy)
├─ tests/                         pytest suite
└─ packaging/ / pyproject.toml / requirements*.txt
```

> The code is organised as a `tgp/` package; the repository root only keeps the
> entry point, resources, tests, packaging and docs. Read-only resources
> (`locales` / `_vendor`) and the program directory are resolved centrally by
> `tgp/paths.py`, so modules no longer depend on `Path(__file__)`-relative
> locations and can be layered freely.

---

## 2. Files

| File | Purpose |
|---|---|
| `tgp/core/cache_source.py` | Cache decryption and reading (TDEF, index, thumbnail cache, frame extraction, output-format filter) |
| `tgp/core/cache_service.py` | Cache service layer: path constants, `load_cache()`, cache cleaning, config I/O |
| `tgp/core/online_core.py` | API core: media detection/naming/proxy, `Worker`/`Prompter`, session hardening, config I/O with DPAPI-encrypted secrets |
| `tgp/core/naming.py` | Output name template: placeholder substitution, size formatting, Windows filename sanitizing |
| `tgp/core/filters.py` | Filter expression: parse/validate `size/date/kind/ext/name` and match items |
| `tgp/core/dedupe.py` | Save-history index: identity key + SHA-256, atomic persistence, skip/record on save |
| `tgp/core/save_report.py` | Save report: per-item status (ok/skipped/failed/cancelled), summary and JSON persistence; only written when there are issues |
| `tgp/core/secret_store.py` | Windows DPAPI credential encryption; passthrough elsewhere (file permissions apply) |
| `tgp/core/tdata_passcode.py` | Telegram 7.3.1 KD2 local-passcode support (Argon2id/scrypt); legacy format stays in tg-scoop |
| `launcher.py` | Thin root entry: calls `tgp.ui.launcher.main()` |
| `tgp/ui/launcher.py` | **Unified launcher**: shows the mode-selection screen, then enters the chosen mode |
| `tgp/ui/shell.py` | Shared workbench shell: top bar / sidebar / command bar / grid / action bar / status bar |
| `tgp/ui/widgets.py` | Custom widgets: `PillButton`, `EmptyState` |
| `tgp/ui/card_renderer.py` | Thumbnail card rendering and info line |
| `tgp/ui/virtual_grid.py` | Canvas virtualized thumbnail grid (reuses visible cells) |
| `tgp/ui/viewer.py` | Shared media viewer: zoom/pan, on-demand original, progress/timeout/cancel, save feedback |
| `tgp/ui/grid_focus.py` | Grid keyboard focus model and key dispatch |
| `tgp/ui/image_cache.py` | Viewer original/preview LRU cache |
| `tgp/ui/log_drawer.py` | Shared log drawer: show/hide, drag height, save reports and failure lines |
| `tgp/ui/report_window.py` | Save-report window: per-item status, open containing folder, retry failures |
| `tgp/ui/dpi.py` | DPI scaling and default window geometry |
| `tgp/ui/icons.py` | Shared line-icon drawing |
| `tgp/ui/cache_app.py` | **Local cache mode** GUI (method ①) |
| `tgp/ui/online_app.py` | **API mode** GUI (method ②, Telethon) |
| `tgp/i18n.py` | Internationalization core: loads language resources, `t(key)` lookups, switches language and notifies the UI to refresh |
| `tgp/ui_kit.py` | GUI-independent helpers (`human_size` / `unique_path` / config I/O / hardware detection, concurrency tier recommendation and low-spec clamping) and shared constants |
| `tgp/ui/lang.py` | Language-switching UI mechanism (`LangMixin`) plus the UI-skeleton methods the two modes share verbatim; used by all three screens |
| `tgp/ui/style.py` | Shared palette + ttk style builders: `register_common()` (containers / text scale / buttons / inputs / checkboxes), `register_progressbar()`, segmented buttons; differences (scrollbar colours) are per-screen |
| `tgp/app_paths.py` | "Data directory" resolution: portable (a `data/` folder next to the program) / user directory, cross-platform; locates all runtime artifacts |
| `tgp/paths.py` | Read-only resource roots and program-directory resolution (source / PyInstaller frozen) |
| `tgp/ui/firstrun.py` | First-run dialog to choose where data is stored (portable / user directory) |
| `locales/zh.json`, `locales/en.json` | Language resource files (Chinese / English, identical key sets) |
| `_vendor/tg_scoop/` | Decryption core (verbatim copy of upstream tg-scoop, MIT, LICENSE included) |
| `run.cmd` | Launcher script (calls `launcher.py`) |
| `requirements.txt` / `requirements-dev.txt` | Runtime / development dependencies (pytest, ruff, mypy, PyInstaller) |
| `pyproject.toml` | Project metadata plus ruff, mypy and pytest configuration (dependencies live only in the .txt files) |
| `tests/` | pytest test suite (see section 6) |
| `LICENSE` | MIT license + third-party attribution + disclaimer |
| `THIRD-PARTY-NOTICES.txt` | Third-party notices shipped inside the release: the bundled trimmed FFmpeg's LGPL license, source URL and rebuild recipe |
| `licenses/` | Full third-party license texts shipped with the release (Python, Tcl/Tk, OpenSSL, Pillow, Telethon, etc.) |
| `CHANGELOG.md` | Change log (Chinese) |
| `README.md` / `README.en.md` | User-facing documentation (Chinese / English) |
| `DEVELOPMENT.md` / `DEVELOPMENT.en.md` | This document (development docs, Chinese / English) |

---

## 3. Where the decryption core comes from, and its boundaries

`_vendor/tg_scoop/` contains four files **copied verbatim** from the upstream project
(`__init__.py`, `exceptions.py`, `tdata_reader.py`, `cache_decryptor.py`). They handle
the part that must not be wrong: parsing the `TDF$` container, deriving the LocalKey
(PBKDF2-HMAC-SHA512), decrypting the local key block with AES-256-IGE, parsing the
`TDEF` container, and decrypting with AES-256-CTR.

Everything **outside** that core is implemented by this project: cache traversal and
indexing, type sniffing, thumbnail generation (including ffmpeg frame extraction), and
all of the GUI and interaction logic.

Load order (see `cache_source.find_decryptor_src()`):
`TG_SCOOP_SRC` environment variable → **`_vendor/` (default)** → sibling `tg-scoop/src`
(development fallback).

---

## 4. Languages (i18n) implementation

### Language resource files

All user-visible strings live in these two files, keyed with **dot-separated
namespaces** (e.g. `cache.setup.browse`):

```
locales/zh.json     Chinese (the default language; the complete key set)
locales/en.json     English (key set strictly identical to zh.json)
```

Values may contain named placeholders, formatted by `t()`. Both files use the **same
key** with different text:

`locales/zh.json`

```json
{ "common.count_selected": "已选 {n} 个　{size}" }
```

`locales/en.json`

```json
{ "common.count_selected": "Selected {n} · {size}" }
```

All string lookups in code go through `i18n.t("key", name=value)`:

```python
from tgp.i18n import t
self.b_save.configure(text=t("cache.bottom.save_n", n=3))   # → Save selected (3)
```

`t()` never raises: if the key is missing in the current language it falls back to the
default language (Chinese), and if it is missing there too it returns the key itself.

### Adding a language (Japanese, for example)

No business code changes are needed — just three steps:

1. **Copy** `locales/zh.json` to `locales/ja.json` and translate the **values**
   (do **not** change the keys);
2. Register the language code and display name in `LANGUAGES` at the top of `i18n.py`:

   ```python
   LANGUAGES = {"zh": "中文", "en": "English", "ja": "日本語"}
   ```

3. Run the self-test to confirm nothing is untranslated and no placeholder is broken:

   ```cmd
   .venv\Scripts\python.exe -m pytest tests/test_i18n.py
   ```

The self-test verifies that the two resource files have identical key sets, that every
value is non-empty and uses identical `{}` placeholders, that every `t("...")` key used
in the source has resources, that switching language notifies the UI, and — in
**English mode** — walks the widget tree of both interfaces (including combo boxes and
canvas text) to confirm no Chinese characters remain.

### Notes

- No third-party localization dependency is used (no gettext / `.po` / `.mo`), only
  JSON plus the standard library.
- Internal identifiers are **never translated**: media kind values
  `image/video/photo/file`, the cache filename prefix `tg_`, file extensions, the
  `YYYY-MM-DD` date-subfolder format, and so on — this keeps existing configuration and
  tests compatible.
- Legacy sort values stored as Chinese text in `cache_config.json` (e.g.
  `"日期 新→旧"`) are migrated to internal keys (`date_desc`) automatically on read, so
  no manual config editing is required.
- `run.cmd` prints its missing-virtualenv notice in plain ASCII (English) — `.cmd`
  files are parsed using the system code page, so non-ASCII there causes trouble.

---

## 5. Installing dependencies

```cmd
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt        :: tool only
.venv\Scripts\pip install -r requirements-dev.txt    :: plus tests and lint (includes the above)
```

---

## 6. Running the tests

```cmd
.venv\Scripts\python.exe -m pytest                   :: everything
.venv\Scripts\python.exe -m pytest -m "not gui"      :: skip the display-dependent GUI tests
.venv\Scripts\python.exe -m pytest -m gui            :: GUI tests only
.venv\Scripts\python.exe -m ruff check .             :: static checks
.venv\Scripts\python.exe -m mypy                     :: type checks (13 pure-logic modules)
```

> For debugging you can also run **`python launcher.py`** directly: launching from a terminal keeps
> console output; only `run.cmd` (which uses `pythonw`) redirects stdout/stderr to `logs/tg_picker.log`.

| Test file | Coverage | Requirements |
|---|---|---|
| `tests/test_i18n.py` | identical key sets, identical placeholders, every source key has resources, switching behaviour; walks both UIs in English mode to prove no Chinese remains | no tdata; the last two need a display |
| `tests/test_cache_source.py` | decryptor discovery, LocalKey derivation, enumerate/decrypt/sniff/thumbnail, index round-trip and invalidation, tdata read-only | real tdata |
| `tests/test_cache_picker_logic.py` | loading the cache, output-type filter, saving (including no-overwrite on name clash), date subfolders, single-item export, cache cleaning (artifacts only), index reuse rate | real tdata |
| `tests/test_online_core.py` | API core imports without Tk; proxy/naming helpers | none |
| `tests/test_naming.py` | Name templates: empty template keeps defaults, all placeholders, no duplicate extension, invalid-character sanitizing | none |
| `tests/test_filters.py` | Filter expressions: field parsing, kind/extension normalization, date and size bounds, error codes | none |
| `tests/test_dedupe.py` | Dedupe index I/O; cache/API saves skip identity or digest duplicates | none |
| `tests/test_save_report.py` | Save report: per-item status, skipped/failed/cancelled stats, JSON only when there are issues | none |
| `tests/test_report_window.py` | Report window: build, per-item rows, retry callback for failures | display |
| `tests/test_cache_service.py` | cache service imports without Tk; rebuildable artifact paths | none |
| `tests/test_security.py` | DPAPI config encryption, log redaction, atomic config writes, Windows reserved device names | none |
| `tests/test_tdata_passcode.py` | 7.3.1 KD2 local passcode: Argon2id / scrypt / legacy PBKDF2 fallback / error mapping | none (synthetic fixtures); optional real-tdata case |
| `tests/test_ui_kit.py` | path helpers (numeric suffix, never overwrite); console-less log capture; EXIF orientation; hardware detection and concurrency tier recommendation | none |
| `tests/test_viewer.py` | viewer logic and GUI: zoom/pan/index, loading overlay, on-demand original, real progress, cancel, preview upgrade, save notice | no tdata; GUI items need a display |
| `tests/test_image_cache.py` | original/preview LRU: item and byte limits, originals not downgraded by previews, clear | none |
| `tests/test_grid_focus.py` | grid keyboard focus: move/page/bounds, auto-scroll into view; both modes' keys and focus ring | none; GUI items need a display |
| `tests/test_gui_online.py` | API mode GUI: window build, queue branches, cell selection, language switch, code prompt round-trip; viewer cache reuse / cancel / oversized hint | display (no network) |
| `tests/test_gui_cache.py` | local cache mode GUI: virtualized rendering, scroll performance, selection actions, language switch, open folder (including fallback) | real tdata + display |
| `tests/test_gui_launcher.py` | unified launcher: mode-selection build, language switch, entering the chosen mode | display (no network) |
| `tests/test_gui_consistency.py` | two-mode UI structure parity: action-bar layout, progress/status positions, section titles, empty state; shared card geometry / palette / styles; shift-click range and video badge | display |
| `tests/test_app_paths.py` | data-directory resolution (portable / user dir / env override), marker persistence, portable fallback when unwritable, both modes share one default export dir | none |
| `tests/test_firstrun.py` | first-run data-location choice (dialog and persistence; no prompt when a choice already exists) | display |
| `tests/test_packaging.py` | packaging-script self-check: LICENSE / third-party notices are bundled and cover the bundled FFmpeg LGPL | none |

- When no tdata is found those tests are **skipped** (not failed); point at one with the
  `TDATA_PATH` environment variable, e.g. `set TDATA_PATH=D:\Telegram\tdata`.
- If your tdata has a **local passcode**, set `TGP_TDATA_PASSCODE` before running the
  real-tdata tests (test-process only; never written to the repository).
- GUI tests are likewise skipped when there is no display (for example Linux without X).
- CI (`.github/workflows/ci.yml`) runs the **full suite** on Ubuntu / Windows × Python 3.11–3.13:
  Linux uses `xvfb-run -a` for a virtual display, so GUI tests execute too; tests that need real
  tdata are still skipped. The release gate runs the same full suite.
- The tests **never** rewrite your language preference (they only call
  `i18n.set_language`, never the preference-writing `on_lang_change`) and never write
  into tdata.

---

## 7. Packaging & release

The release artifact is a **standalone bundle**: built once per platform (currently
**Windows / Linux**; macOS will be added once it can be verified on real hardware) with
the slimmed ffmpeg bundled inside, so users just download, unzip and run (no Python, no
dependency installation). Build scripts live in `packaging/`:

```cmd
:: 1) build the decode-only minimal ffmpeg (~5MB; needs gcc + nasm + make)
bash packaging/build_ffmpeg.sh ffmpeg-bin
:: 2) build the onedir bundle (defaults to dist/tg-picker)
python packaging/build_app.py ffmpeg-bin/ffmpeg.exe --dist dist
```

- On Windows, run step 1 under **Git Bash + MinGW-w64** (`gcc` / `nasm` / `mingw32-make`).
  Note: inside Git Bash, `find` is shadowed by Windows' `find.exe` (`FIND: Parameter format not
  correct`); run `export PATH="/usr/bin:/bin:$PATH"` first (CI uses an msys2 shell and is unaffected).
- Pushing a tag (`v*`) triggers `.github/workflows/release.yml`:
  - `gate` runs ruff / mypy / pytest and verifies that the tag matches the
    `pyproject.toml` version
  - `ubuntu-22.04` / `windows-latest` build once each; artifacts are named
    `tg-picker-<version>-linux-x64.zip` / `tg-picker-<version>-win64.zip`
  - `publish` collects the artifacts, writes `SHA256SUMS.txt` and creates a **draft**
    Release; review its notes and assets on GitHub before publishing
  - a manual `workflow_dispatch` only builds and uploads workflow artifacts, without
    creating a Release
  - macOS will be added back to the matrix once it can be verified on real hardware
- **Binaries are not committed**: the repo holds only the build scripts and the `configure`
  recipe (`packaging/build_ffmpeg.sh`); `dist/` and `build/` are git-ignored.

---

## 8. Code style

- `ruff` runs only deterministic checks (`E/F/I/UP/B`, plus McCabe complexity `C90 <= 15` and
  naming `N`) and performs **no** reformatting; `_vendor/` is excluded.
- `mypy` covers only the **pure-logic** modules (`core/cache_source`, `core/cache_service`,
  `core/online_core`, `core/naming`, `core/filters`, `core/dedupe`, `core/secret_store`,
  `core/tdata_passcode` and the shared leaf modules `ui_kit` / `ui/lang` / `ui/style` /
  `i18n` / `app_paths`); the two large GUI files are not included yet.
- Line endings are enforced by `.gitattributes`: source and config are LF, `.cmd`/`.bat`
  are CRLF. If you cloned the repository before these rules existed, normalise once:

  ```cmd
  git add --renormalize .
  git commit -m "chore: normalize line endings to LF"
  ```

---

## 9. Credits

- The decryption core comes from **[GarrettFynn/tg-scoop](https://github.com/GarrettFynn/tg-scoop)**
  (MIT) — it turned Telegram Desktop's `tdata` key derivation and `TDEF` cache
  decryption into a reusable implementation. This project reuses those four files
  (see `_vendor/README.md`); everything this project implements itself is cache
  traversal and indexing, type sniffing, thumbnails and frame extraction, and all of
  the GUI and interaction logic.
- Upstream writing that algorithm down clearly is what made this tool possible.
