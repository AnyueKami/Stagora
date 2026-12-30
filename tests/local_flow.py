"""Offline browser acceptance fixture. Takes a fresh screenshot, returns 125 without Chromium."""

import os
from pathlib import Path
import sys


def main(folder):
    try:
        from playwright.sync_api import sync_playwright, Error
    except ImportError:
        return 125
    folder = Path(folder)
    with sync_playwright() as pw:
        local = Path(os.environ.get("LOCALAPPDATA", ".")) / "ms-playwright"
        try:
            browser = pw.chromium.launch(
                executable_path=next(
                    local.glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"), None
                )
            )
        except Error:
            return 125
        page = browser.new_page(viewport={"width": 480, "height": 260})
        page.set_content("""<style>body{background:#14253d;color:white;font:20px system-ui;padding:24px}
        button{background:#80e8d7;border:0;border-radius:6px;padding:12px}</style>
        <h2>Training camp</h2><button>Collect reward</button><p>0 coins</p>
        <script>let coins=0;document.querySelector("button").onclick=()=>{
        document.querySelector("p").textContent=coins?"Already collected":(coins=10)+" coins"}</script>""")
        log = []
        for expected, item in (("10 coins", "AC01"), ("Already collected", "AC02")):
            page.click("button")
            actual = page.inner_text("p")
            if actual != expected:
                raise AssertionError(actual)
            log.append(item + " " + actual)
        page.screenshot(path=str(folder / "proof-reward.png"))
        browser.close()
        (folder / "proof-reward.log").write_text("\n".join(log), encoding="utf8")
        print("\n".join(log))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
