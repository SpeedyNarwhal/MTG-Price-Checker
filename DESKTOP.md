# Desktop app (Windows)

Local FastAPI + React UI in a pywebview window. Imaginaire uses Chrome CDP on this machine.

## Install

```powershell
cd C:\path\to\mtg-price-checker
python -m pip install -e ".[desktop,browser,dev]"
python -m playwright install chromium
```

Imaginaire drives your installed **Google Chrome** (hidden) over CDP; Playwright's bundled Chromium is only used by `--use-browser` for the Shopify stores.

## One-file executable

```powershell
.\build-exe.bat
```

Output: `dist\MTG-Price-Checker.exe` (uses `assets/app.ico`)

Double-click to run. Imaginaire still uses your installed Google Chrome (launched/closed by the app). First launch can be slower while the exe unpacks.

Regenerate the icon:

```powershell
python scripts/generate_app_icon.py
```

Requires Node.js on the build machine (frontend build). The finished `.exe` does not need Node.

## Run from source

```powershell
.\run-app.bat
```

Or:

```powershell
cd web\frontend
npm install
npm run build
cd ..\..
python -m mtg_price_checker.desktop
```

API-only (browser tab):

```powershell
python -m mtg_price_checker.app
```

Then open `http://127.0.0.1:8765/`.

Dev UI with Vite proxy:

```powershell
# terminal 1
python -m mtg_price_checker.app

# terminal 2
cd web\frontend
npm run dev
```

## Imaginaire

1. Enable **Imaginaire** and start a run.
2. The app starts your installed Chrome **off-screen** (port `9222`, profile `~\.mtg-chrome-profile`). You only see a taskbar icon.
3. Cloudflare normally clears on its own. If it asks for a human check, the Chrome window moves on-screen; solve it and the window hides again.
4. When the run finishes (or errors/cancels), the hidden Chrome is closed automatically.

If Chrome is already running with remote debugging on that port, the app reuses it, never moves its window, and does **not** close it.

## Releasing

The app checks GitHub's latest release once at launch and shows a banner with a download link when it is newer than the running version.

1. Bump `__version__` in `src/mtg_price_checker/__init__.py` (the only version source; `pyproject.toml` reads it).
2. Build with `.\build-exe.bat`.
3. Create a GitHub release tagged `vX.Y.Z` matching `__version__` exactly, and attach `dist\MTG-Price-Checker.exe`. Drafts and prereleases are ignored by the check.

## Notes

- Server binds to `127.0.0.1` only.
- One price-check job at a time.
- Frontend build output is served from `web/frontend/dist`.
- When a run finishes (success, cancel, or error), Windows shows a toast notification.
