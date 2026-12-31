"""Optional browser service. Loaded only on a render that requests snapshots."""
from pathlib import Path
import os
from urllib.parse import quote
from .assets import text_bytes
from .preview import local_server


def snapshots(stage, routes, ready, *, visit=None):
    from playwright.sync_api import sync_playwright
    with local_server(stage) as origin, sync_playwright() as api:
        installed = [Path(os.environ.get(var, '')) / exe
                     for var, exe in [('ProgramFiles(x86)', 'Microsoft/Edge/Application/msedge.exe'),
                                      ('ProgramFiles', 'Google/Chrome/Application/chrome.exe')]]
        binary = next((str(p) for p in installed if p.is_file()), None)
        browser = api.chromium.launch(headless=True, executable_path=binary)
        try:
            page = browser.new_page()
            documents = {}
            for path in routes:
                route = quote(path.relative_to(stage).as_posix())
                response = page.goto(origin + route)
                if not response.ok:
                    raise ValueError(f'Cannot load {route}')
                if visit:
                    visit(page, route)
                page.wait_for_selector(ready)
                documents[path] = page.content()
            for path, html in documents.items():
                path.write_bytes(text_bytes(html))
        finally:
            browser.close()
