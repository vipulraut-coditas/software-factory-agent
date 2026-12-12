"""Real-browser smoke check with Playwright (optional dependency). Never raises.

FACTORY_START_CMD  starts the app (e.g. `pnpm dev`), FACTORY_APP_URL is the page to open.
Returns {ok, status, title, screenshot, console_errors, detail}. If Playwright or the app
isn't available, ok is None (skipped), not False, so a missing browser never blocks a push."""
from __future__ import annotations

import os
import subprocess
import time
import urllib.request
from pathlib import Path

from .gitutil import kill_tree


def _wait(url: str, secs: int) -> bool:
    end = time.time() + secs
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            time.sleep(1.5)
    return False


def smoke(repo, run_dir, url: str = "", start_cmd: str = "", paths: list[str] | None = None, wait: int = 90) -> dict:
    url = url or os.getenv("FACTORY_APP_URL", "")
    start_cmd = start_cmd or os.getenv("FACTORY_START_CMD", "")
    if not url:
        return {"ok": None, "detail": "FACTORY_APP_URL not set; browser check skipped"}
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"ok": None, "detail": "playwright not installed; browser check skipped"}
    proc = None
    shots = Path(run_dir) / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    try:
        if start_cmd and not _wait(url, 2):
            full = f'cmd.exe /s /c "{start_cmd}"' if os.name == "nt" else start_cmd
            proc = subprocess.Popen(full, shell=os.name != "nt", cwd=str(repo), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        if not _wait(url, wait):
            return {"ok": False, "detail": f"app did not come up at {url} within {wait}s"}
        errors, results = [], []
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            page = b.new_page()
            page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            for i, path in enumerate(paths or ["/"]):
                resp = page.goto(url.rstrip("/") + path, wait_until="networkidle", timeout=30000)
                shot = shots / f"page{i}.png"
                page.screenshot(path=str(shot), full_page=True)
                results.append({"path": path, "status": resp.status if resp else None,
                                "title": page.title(), "screenshot": str(shot)})
            b.close()
        ok = all((r["status"] or 0) < 400 for r in results) and not errors
        return {"ok": ok, "pages": results, "console_errors": errors[:10],
                "detail": "ok" if ok else "page error or console errors"}
    except Exception as e:
        return {"ok": None, "detail": f"browser check could not run: {type(e).__name__}: {str(e)[:200]}"}
    finally:
        if proc:
            kill_tree(proc)
