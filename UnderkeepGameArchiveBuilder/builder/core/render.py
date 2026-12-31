"""Render trusted site templates without normalizing their output markup."""
from html import escape
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from xml.etree import ElementTree as ET

from .assets import text_bytes
from .publish import member

SITEMAP_NAMESPACE = 'http://www.sitemaps.org/schemas/sitemap/0.9'
XHTML_NAMESPACE = 'http://www.w3.org/1999/xhtml'


def public_path(path, *, home='', encode=False):
    route = path.removesuffix('index.html')
    return (quote(route, safe='/') if encode else route) or home


def root_prefix(path, *, home='./'):
    return '../' * (len(PurePosixPath(path).parts) - 1) or home


def fill(template, replacements):
    """Apply literal replacements in order. Callers escape text, not trusted HTML fragments."""
    for marker, value in replacements.items():
        template = template.replace(marker, value)
    return template


def stylesheet(url):
    return f'<link rel="stylesheet" href="{escape(url, quote=True)}">'


def script(url, *, defer=False, detail=False):
    flags = (' defer' if defer else '') + (' data-detail' if detail else '')
    return f'<script src="{escape(url, quote=True)}"{flags}></script>'


def document(title, body, *, lang='zh-Hant', head='', body_attrs='', theme=None, compact=False):
    """A minimal shell. head, body_attrs and body contain pre-rendered markup."""
    opening = f'<!doctype html><html lang="{escape(lang)}"><head>'
    meta = ('<meta charset="utf-8">', '<meta name="viewport" content="width=device-width,initial-scale=1">')
    theme_tag = [f'<meta name="theme-color" content="{escape(theme)}">'] if theme else []
    header = [*meta, *theme_tag, f'<title>{escape(title)}</title>', head]
    if compact:
        return opening + ''.join(header) + f'</head><body{body_attrs}>{body}</body></html>'
    return '\n'.join(['<!doctype html>', f'<html lang="{escape(lang)}">', '<head>', *header,
                      '</head>', f'<body{body_attrs}>', body, '</body>', '</html>', ''])


def write_pages(root, documents, *, newline=None):
    """Consume a stream of (relative filename, markup) pairs in its original order."""
    root = Path(root).resolve()
    seen = set()
    for name, text in documents:
        path = member(root, name)
        if path in seen:
            raise ValueError(f'Duplicate output route: {name}')
        seen.add(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if newline is None:
            path.write_bytes(text_bytes(text))
        else:
            path.write_text(text, encoding='utf8', newline=newline)


def snapshot_pages(page, root, routes, capture):
    """Use an existing browser session, keeping the route-specific JS in the plugin.

    capture(page, route) returns a filename, HTML and a per-page verification record.
    """
    records = []

    def documents():
        for route in routes:
            name, markup, record = capture(page, route)
            yield name, markup
            records.append(record)

    write_pages(root, documents())
    return records


def sitemap(entries, *, indent=False, declaration='<?xml version="1.0" encoding="UTF-8"?>',
            compact=False, multilingual=False):
    """Serialize ordered (canonical URL, alternate URLs by language) pairs.

    Keep element spacing and the XML declaration explicit for published archives.
    """
    attrs = {'xmlns': SITEMAP_NAMESPACE}
    if multilingual:
        attrs['xmlns:xhtml'] = XHTML_NAMESPACE
    root = ET.Element('urlset', attrs)
    for url, alternatives in entries:
        row = ET.SubElement(root, 'url')
        ET.SubElement(row, 'loc').text = url
        for lang, href in alternatives.items():
            if not multilingual:
                raise ValueError('Alternate links require multilingual=True')
            ET.SubElement(row, 'xhtml:link', rel='alternate', hreflang=lang, href=href)
    if compact:
        # ElementTree emits the original lowercase declaration and spaced empty tags.
        return ET.tostring(root, encoding='utf-8', xml_declaration=True)
    if indent:
        ET.indent(root, space='  ')
    else:
        root.text = '\n'
        for row in root:
            row.tail = '\n'
    text = ET.tostring(root, encoding='unicode')
    if not indent:
        text = text.replace(' />', '/>')
    return (declaration + '\n' + text + '\n').encode('utf8')
