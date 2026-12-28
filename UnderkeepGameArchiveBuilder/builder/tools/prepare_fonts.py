"""Rebuild the WOFF2s from google/fonts ofl/{notoserif,notoserifjp,notoseriftc,notoserifsc}."""

import argparse
import json
import shutil
import subprocess
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont


ROOT = Path(__file__).resolve().parents[3]


def western_characters():
    characters = set(range(32, 127))
    for catalog in (ROOT / 'locales').glob('*/*.json'):
        code = catalog.parent.name
        if code == 'ja' or code.startswith('zh-'):
            continue
        strings = json.loads(catalog.read_text(encoding='utf-8'))
        characters.update(ord(char) for text in strings.values() for char in text
                          if unicodedata.category(char) != 'Cc')
    return characters


def unicode_range(codepoints):
    ranges = []
    for codepoint in sorted(codepoints):
        if ranges and codepoint == ranges[-1][1] + 1:
            ranges[-1][1] = codepoint
        else:
            ranges.append([codepoint, codepoint])
    return ','.join(f'U+{start:X}' if start == end else f'U+{start:X}-{end:X}' for start, end in ranges)


def prepare(source, destination, characters):
    options = subset.Options()
    options.layout_features = ['*']
    options.name_IDs = ['*']
    options.name_languages = ['*']
    with TTFont(source, recalcTimestamp=False) as font:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(unicodes=characters)
        subsetter.subset(font)
        if any(axis.axisTag == 'wdth' for axis in font['fvar'].axes):
            instantiateVariableFont(font, {'wdth': 100}, inplace=True)
        font.flavor = 'woff2'
        font.save(destination)
        return set(font.getBestCmap())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Directory containing the original TTFs')
    parser.add_argument('--cjk-only', action='store_true', help='Keep the published Western font')
    args = parser.parse_args()
    directory = args.directory
    rendered = json.loads(subprocess.check_output(
        ['node', str(Path(__file__).with_name('heading-characters.mjs'))], cwd=ROOT, encoding='utf-8'))
    with TemporaryDirectory() as temp:
        output = Path(temp)
        if args.cjk_only:
            with TTFont(ROOT / 'fonts' / 'noto-serif.woff2') as font:
                latin = set(font.getBestCmap())
        else:
            latin = prepare(directory / 'NotoSerif[wdth,wght].ttf', output / 'noto-serif.woff2', western_characters())
        template = Path(__file__).with_name('headings.css').read_text(encoding='utf-8')
        sheet = template.replace('{{western-range}}', unicode_range(latin))
        for code, region in [('zh-TW', 'tc'), ('zh-CN', 'sc'), ('ja', 'jp')]:
            chars = set(map(ord, rendered[code]))
            source = directory / f'NotoSerif{region.upper()}[wght].ttf'
            supported = prepare(source, output / f'noto-serif-{region}.woff2', chars)
            missing = chars - supported
            if missing:
                raise ValueError(f'{code} needs more heading glyphs: {unicode_range(missing)}')
            sheet = sheet.replace('{{' + region + '-range}}', unicode_range(supported))
        (output / 'headings.css').write_text(sheet, encoding='utf-8', newline='\n')
        for file in output.iterdir():
            shutil.copyfile(file, ROOT / 'fonts' / file.name)
