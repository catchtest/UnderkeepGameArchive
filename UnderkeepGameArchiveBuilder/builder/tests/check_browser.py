"""Optional Playwright regression for an existing plain or minified Underkeep site."""
import argparse
import json
import os
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))
from core.preview import Handler, local_server

PROJECT = BUILDER.parents[1]
MOUNT = '/UnderkeepGameArchive/'


class PagesHandler(Handler):
    """Only serve files under the published prefix, never at the origin root."""

    def translate_path(self, path):
        if not path.startswith(MOUNT):
            return ''
        return super().translate_path(path[len(MOUNT) - 1:])

    def log_message(self, *args):
        pass


def check(page, base):
    page.goto(base)
    selected = page.locator('#site-language option:checked')
    expect(selected).to_have_attribute('lang', 'zh-TW')
    page.wait_for_function('async () => (await navigator.serviceWorker.getRegistration())?.active?.state === "activated"')
    scope = page.evaluate('async () => (await navigator.serviceWorker.getRegistration()).scope')
    if scope != base:
        raise AssertionError(f'Unexpected service worker scope {scope}')

    # Preserve both query and hash when changing language from a running guide.
    page.locator('.archive-links a[href="?view=guide#items"]').click()
    tiles = page.locator('#detail .item-tile')
    expect(tiles.first).to_be_visible()
    japanese = page.locator('#site-language option[lang="ja"]')
    page.select_option('#site-language', value=japanese.get_attribute('value'))
    expect(page).to_have_url(base + 'ja/?view=guide#items')
    expect(tiles.first).to_be_visible()
    page.goto(base)
    expect(selected).to_have_attribute('lang', 'ja')

    # A direct link also exercises the language-specific data bundles.
    locales = sorted(path for path in (PROJECT / 'locales').iterdir() if path.is_dir())
    expect(page.locator('#site-language option')).to_have_count(len(locales))
    for folder in locales:
        page.goto(base + folder.name + '/?view=guide#items')
        expect(selected).to_have_attribute('lang', folder.name)
        labels = json.loads((folder / 'common.json').read_bytes())
        expect(page.locator('#page-title')).to_have_text(labels['common.item-catalog'])
        expect(tiles.first).to_be_visible()

    page.goto(base + 'en/?view=map#Starting_forest')
    image = page.locator('#map-svg image[href*="images/maps/Starting_forest.webp"]')
    expect(image).to_be_visible()
    page.locator('#maps-toggle').click()
    expect(page.locator('#map-query')).to_be_visible()
    return len(locales)


def main(site):
    with local_server(site, PagesHandler) as origin, sync_playwright() as playwright:
        base = origin.rstrip('/') + MOUNT
        installed = [Path(os.environ[var]) / path for var, path in (
            ('ProgramFiles(x86)', 'Microsoft/Edge/Application/msedge.exe'),
            ('ProgramFiles', 'Google/Chrome/Application/chrome.exe')) if var in os.environ]
        binary = next((file for file in installed if file.is_file()), None)
        errors = []

        def local_only(route):
            if route.request.url.startswith(base):
                return route.continue_()
            errors.append(f'Outside the site prefix: {route.request.url}')
            route.abort()

        with playwright.chromium.launch(headless=True, executable_path=binary) as browser:
            context = browser.new_context(locale='zh-HK')
            context.route('**/*', local_only)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('response', lambda r: errors.append(f'{r.status} {r.url}') if r.status >= 400 else None)
            count = check(page, base)
        if errors:
            raise AssertionError('\n'.join(errors))
        print(f'PASS: {count} locales, saved language, item links, map and worker scope at {MOUNT}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', type=Path, default=PROJECT / 'dist')
    main(parser.parse_args().site.resolve(strict=True))
