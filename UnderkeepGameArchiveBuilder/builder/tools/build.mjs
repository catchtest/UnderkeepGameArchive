import { lstat, mkdir, readdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { dirname, extname, join, posix, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { gzip } from 'node:zlib';
import compiler from '../core/execution/esbuild.cjs';
import { readHeadingCharacters } from './heading-characters.mjs';

const start = performance.now();
const BATCH_SIZE = 32;
const root = fileURLToPath(new URL('../../../', import.meta.url));
const source = join(root, 'src');
const output = join(root, 'dist');
const { values } = parseArgs({ options: {
  'default-locale': { type: 'string', default: 'en' },
  // The Builder reads the rendered files from stdout. This directory is read-only.
  archive: { type: 'string' },
  reuse: { type: 'boolean' },
  minify: { type: 'boolean' },
  serve: { type: 'boolean' },
  open: { type: 'boolean' }
} });
const archive = values.archive !== undefined;
if (archive && (!values.archive || values.serve || values.open)) throw new Error('Invalid archive options');
if (values.reuse && !archive) throw new Error('Reuse requires an archive');
const reuse = values.reuse ? JSON.parse((await import('node:fs')).readFileSync(0, 'utf8')) : null;
const changedMessages = new Set();
const changedLocales = new Set(reuse?.changes.map(path => path.split('/')[1]));
const localEdit = reuse?.pages && reuse.changes.every(path => path.startsWith('locales/'));
const defaultLocale = values['default-locale'];
const localeRoot = join(root, 'locales');
const publicRoot = 'https://catchtest.github.io/UnderkeepGameArchive/';
const gameVersion = '1.0.8';
const siteAuthor = '蕭雲';
const optimizerUrl = new URL('./pool-strings.mjs', import.meta.url);
const [esbuild, stringOptimizer, scriptLocalizer, optimizerSource, astSource] = values.minify ? await Promise.all([
  import('esbuild'), import(optimizerUrl), import('./localized-scripts.mjs'),
  readFile(optimizerUrl), readFile(new URL('./script-ast.mjs', import.meta.url))
]) : [];
const optimizerRevision = esbuild && digest(Buffer.concat([optimizerSource, astSource]));
const compilerRevision = esbuild && compiler.compilerRecipe();
const compileCache = join(root, 'node_modules', '.cache', 'underkeep-compile.json');
const cacheSource = esbuild ? await readIfPresent(compileCache, 'utf8') : undefined;
let previousCompiles = {};
try {
  previousCompiles = JSON.parse(cacheSource ?? '{}') ?? {};
} catch (error) {
  if (!(error instanceof SyntaxError)) throw error;
}
const nextCompiles = new Map();
const verifiedOutputs = new Set();
let compiled = 0;

async function readIfPresent(file, encoding) {
  try {
    return await readFile(file, encoding);
  } catch (error) {
    if (error.code !== 'ENOENT' && error.code !== 'ENOTDIR' && error.code !== 'EISDIR') throw error;
  }
}

function digest(content) {
  return createHash('sha256').update(content).digest('hex');
}

async function mapBatches(entries, transform) {
  const results = [];
  for (let i = 0; i < entries.length; i += BATCH_SIZE) {
    results.push(...await Promise.all(entries.slice(i, i + BATCH_SIZE).map(transform)));
  }
  return results;
}

async function readTree(directory, encoding) {
  const entries = (await readdir(directory, { recursive: true, withFileTypes: true }))
    .filter(entry => entry.isFile());
  const files = await mapBatches(entries, async entry => {
    const path = join(entry.parentPath, entry.name);
    const content = await readFile(path, encoding);
    return [relative(directory, path), encoding === 'utf8' ? content.replaceAll('\r\n', '\n') : content];
  });
  return new Map(files);
}

async function compile(file, text, pending) {
  if (!esbuild) return Buffer.from(text);
  const loader = extname(file).slice(1);
  if (loader !== 'css' && loader !== 'js') return Buffer.from(text);
  const request = {
    kind: loader, filename: file, trim: false,
    options: { legalComments: 'inline', minifyIdentifiers: true }
  };
  const signature = loader === 'js' ? [stringOptimizer.parserVersion, optimizerRevision] : null;
  const input = digest(JSON.stringify([esbuild.version, compilerRevision, request, signature, text]));
  const cached = previousCompiles[file];
  if (Array.isArray(cached) && cached[0] === input) {
    const content = await readIfPresent(join(values.archive ?? output, file));
    if (content && digest(content) === cached[1]) {
      nextCompiles.set(file, cached);
      verifiedOutputs.add(file);
      return content;
    }
  }
  const code = await compiler.compile(esbuild, { ...request, code: text });
  compiled++;
  if (pending && loader === 'js') {
    pending.push({ file, input, code });
    return;
  }
  const content = Buffer.from(loader === 'js' ? stringOptimizer.poolStrings(code) : code);
  nextCompiles.set(file, [input, digest(content)]);
  return content;
}

function revisionTable(entries) {
  const table = Object.fromEntries(entries);
  return JSON.stringify(Object.fromEntries(Object.keys(table).sort().map(key => [key, table[key]])));
}

const localeDirs = (await readdir(localeRoot, { withFileTypes: true })).filter(entry => entry.isDirectory());
const [locales, sourceByPath, images, fonts] = await Promise.all([
  Promise.all(localeDirs.map(entry => entry.name).sort().map(readLocale)),
  readTree(source, 'utf8'),
  readTree(join(root, 'images')),
  readTree(join(root, 'fonts'))
]);
const headingCSS = fonts.get('headings.css').toString('utf8').replaceAll('\r\n', '\n');
const fontCharacters = new Map();
for (const [face] of headingCSS.matchAll(/@font-face\s*\{[^}]+\}/g)) {
  const filename = face.match(/url\("([^"?]+)(?:\?[^"]*)?"\)/)?.[1];
  if (!fonts.has(filename)) throw new Error('Missing heading font: ' + filename);
  const ranges = face.match(/unicode-range:\s*([^;]+);/)?.[1];
  if (!ranges) throw new Error('Missing character ranges for ' + filename);
  const characters = new Set();
  for (const range of ranges.split(',')) {
    const [, first, last] = /^U\+([0-9A-F]+)(?:-([0-9A-F]+))?$/.exec(range.trim());
    const end = parseInt(last ?? first, 16);
    for (let value = parseInt(first, 16); value <= end; value++) characters.add(String.fromCodePoint(value));
  }
  fontCharacters.set(filename, characters);
}

async function readLocale(code) {
  if (Intl.getCanonicalLocales(code)[0] !== code) throw new Error('Use the canonical locale code for ' + code);
  if (localEdit && !changedLocales.has(code)) {
    return { code, messages: new Map(Object.entries(reuse.pages[code])) };
  }
  const path = join(localeRoot, code);
  const messages = new Map();
  const filenames = (await readdir(path)).filter(name => name.endsWith('.json')).sort();
  const catalogs = await mapBatches(filenames, async file => [file, await readFile(join(path, file), 'utf8')]);
  // These exact catalogues already passed the duplicate and type checks.
  if (reuse && !changedLocales.has(code)) {
    const tables = catalogs.map(([, text]) => JSON.parse(text));
    const get = key => tables.find(table => Object.hasOwn(table, key))?.[key];
    return { code, messages: { get, has: key => get(key) !== undefined } };
  }
  for (const [file, catalog] of catalogs) {
    const changed = reuse?.changes.includes('locales/' + code + '/' + file);
    for (const [key, message] of Object.entries(JSON.parse(catalog))) {
      if (changed) changedMessages.add(key);
      if (messages.has(key)) throw new Error(`Duplicate ${code} key ${key} in ${file}`);
      if (typeof message !== 'string') throw new Error(`Expected ${code} text for ${key} in ${file}`);
      messages.set(key, message);
    }
  }
  return { code, messages };
}

const cjkFonts = { 'zh-TW': 'noto-serif-tc.woff2', 'zh-CN': 'noto-serif-sc.woff2', ja: 'noto-serif-jp.woff2' };
const languageOrder = code => code === 'zh-TW' ? 1 : code === 'zh-CN' ? 2 : 0;
locales.sort((a, b) => languageOrder(a.code) - languageOrder(b.code));
const edited = locales.filter(locale => changedLocales.has(locale.code));
const active = localEdit ? edited : locales;
// CSS and the site bootstrap cannot affect heading characters. A changed index
// template can affect every language, even when catalogue files did not change.
const checkFonts = reuse && !reuse.changes.includes('src/index.html') ? edited : active;
const messagesByCode = new Map(checkFonts.map(({ code, messages }) => [code, messages]));
const headings = checkFonts.length && await readHeadingCharacters([...messagesByCode.keys()], messagesByCode, sourceByPath);
for (const { code } of checkFonts) {
  const filename = cjkFonts[code] ?? 'noto-serif.woff2';
  const characters = fontCharacters.get(filename);
  if (!characters) throw new Error('Missing heading font rule for ' + filename);
  const required = new Set(headings[code]);
  const missing = [...required].filter(char => !characters.has(char));
  const unused = cjkFonts[code] ? [...characters].filter(char => !required.has(char)) : [];
  if (missing.length || unused.length) {
    throw new Error(`Regenerate ${filename} for ${code} with UnderkeepGameArchiveBuilder/builder/tools/prepare_fonts.py (missing: ${missing.join('')}, unused: ${unused.join('')})`);
  }
}
const rootLocale = locales.find(locale => locale.code === defaultLocale);
if (!rootLocale) throw new Error('Unknown default locale: ' + defaultLocale);
const alternateLinks = [...locales.map(({ code }) =>
  `<link rel="alternate" hreflang="${code}" href="${publicRoot}${code}/">`),
  `<link rel="alternate" hreflang="x-default" href="${publicRoot}">`].join('\n');

const files = new Map();
const assetRevisions = new Map();
// Independent plain builds can carry forward entire unaffected languages.
if (localEdit) {
  const kept = new Set(locales.filter(locale => !changedLocales.has(locale.code)).map(locale => locale.code));
  for (const [path, revision] of Object.entries(reuse.revisions)) {
    if (kept.has(path.split('/')[0])) assetRevisions.set(path, revision);
  }
}
const webPath = path => path.split(sep).join('/');
function addCachedAsset(file, content) {
  files.set(file, content);
  assetRevisions.set(webPath(file), digest(content).slice(0, 16));
}

const sharedTemplates = new Set(['css/site.css', 'css/map.css', 'css/guide.css', 'css/sheet.css', 'scripts/map-art.js']);
const compress = promisify(gzip);

if (esbuild) {
  // Only browsers without native gzip decompression request this module.
  const license = await readFile(join(root, 'node_modules', 'fflate', 'LICENSE'), 'utf8');
  const fallback = await compiler.compile(esbuild, {
    kind: 'js', code: 'export { gunzipSync } from "fflate";', resolveDir: root, format: 'esm', trim: false,
    options: { charset: 'ascii', legalComments: 'eof', banner: { js: '/*! ' + license.trim() + ' */' } }
  });
  addCachedAsset(join('scripts', 'gunzip.js'), Buffer.from(fallback));
}

// Store adjacent portraits as byte ranges in one download. Keep each group
// small for a single map detail, without decoding or re-encoding any WebP.
function packPortraits(template) {
  const portraits = new Map();
  let batch = [];
  let bytes = 0;
  let index = 0;
  const portraitPath = () => join('images', 'enemies', index + '.bin');
  function emitPortraits() {
    addCachedAsset(portraitPath(), Buffer.concat(batch));
    index++;
    batch = [];
    bytes = 0;
  }
  function packPortrait(_, asset, name) {
    if (portraits.has(asset)) return portraits.get(asset);
    const file = join('enemies', name);
    const content = images.get(file);
    if (!content) throw new Error('Missing enemy portrait: ' + asset);
    if (batch.length && bytes + content.length > 24 * 1024) emitPortraits();
    const path = webPath(portraitPath());
    const reference = JSON.stringify([path + '?v={{rev:' + path + '}}', bytes, content.length]);
    portraits.set(asset, reference);
    batch.push(content);
    bytes += content.length;
    images.delete(file);
    return reference;
  }
  const portraitUrl = /"(images\/enemies\/([\w.-]+\.webp))(?:\?v=\{\{rev:\1\}\})?"/g;
  const script = template.replace(portraitUrl, packPortrait);
  if (batch.length) emitPortraits();
  return script;
}
const enemyScript = join('scripts', 'data', 'guide', 'enemies.js');
sourceByPath.set(enemyScript, packPortraits(sourceByPath.get(enemyScript)));

for (const [file, content] of images) addCachedAsset(join('images', file), content);
const mapImageRevisions = revisionTable([...assetRevisions].filter(([file]) => file.startsWith('images/maps/')));
for (const [file, content] of fonts) {
  if (extname(file) === '.woff2') addCachedAsset(join('fonts', file), content);
  else if (file !== 'headings.css') files.set(join('fonts', file), content);
}
// Both stylesheets are needed on every page. Keep font URLs relative to css/site.css.
const siteStyle = join('css', 'site.css');
const revisionedHeadings = headingCSS.replace(/url\("([\w.-]+\.woff2)(?:\?[^"]*)?"\)/g,
  'url("../fonts/$1?v={{rev:fonts/$1}}")');
sourceByPath.set(siteStyle, revisionedHeadings + '\n' + sourceByPath.get(siteStyle));

const jsString = value => JSON.stringify(value).slice(1, -1);
const singleQuoted = value => jsString(value).replace(/\\"|'/g, match => match === "'" ? "\\'" : '"');
const identifier = /^[$_\p{ID_Start}][$\u200C\u200D\p{ID_Continue}]*$/u;
const markupText = value => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const cssString = value => value.replace(/["\\\u0000-\u001f\u007f]/g, char => '\\' + char.codePointAt(0).toString(16) + ' ');
const defaultFormat = { '.js': jsString, '.css': cssString, '.html': markupText, '.svg': markupText };
const formats = {
  length: value => String(value.length),
  sq: singleQuoted,
  key: value => identifier.test(value) ? value : JSON.stringify(value),
  member: value => identifier.test(value) ? '.' + value : '[' + JSON.stringify(value) + ']',
  re: value => value.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&'),
  pattern: value => value,
  json: value => JSON.stringify(JSON.parse(value)),
  attr: value => markupText(value).replaceAll('"', '&quot;')
};

function messageFor({ code, messages }, key, file) {
  const message = messages.get(key);
  if (message === undefined) throw new Error(`Missing ${code} text for ${key} in ${file}`);
  return message;
}

function languageMenu(current, directory) {
  const label = formats.attr(messageFor(current, 'site.language-switcher', 'index.html'));
  const options = locales.map(locale => {
    const name = markupText(messageFor(locale, 'site.language-name', 'index.html'));
    const path = posix.relative(directory, locale.code);
    const url = path ? path + '/' : './';
    return '<option lang="' + locale.code + '" value="' + url + '"' +
      (locale === current ? ' selected' : '') + '>' + name + '</option>';
  });
  if (locales.length === 1) return '';
  return '  <select id="site-language" aria-label="' + label + '">' + options.join('') + '</select>\n';
}

function languageAttribute(language) {
  return language ? ' lang="' + formats.attr(language) + '"' : '';
}

function footerCredit(locale) {
  const before = markupText(messageFor(locale, 'site.home.credit-before-link', 'index.html'));
  const paragraph = '<p' + languageAttribute(locale.messages.get('site.home.credit-language')) + '>' + before;
  const key = 'site.home.translator';
  if (!locale.messages.has(key)) return paragraph + '</p>';
  const translator = markupText(messageFor(locale, key, 'index.html'));
  const after = markupText(messageFor(locale, 'site.home.credit-after-link', 'index.html'));
  const url = formats.attr(messageFor(locale, 'site.home.translator-url', 'index.html'));
  const lang = languageAttribute(locale.messages.get('site.home.translator-language'));
  return paragraph + '<a href="' + url + '" target="_blank" rel="noopener noreferrer"' + lang + '>' + translator + '</a>' + after + '</p>';
}

const flowTextStyles = `
  .flow-copy {
    display: flex; flex-direction: column; justify-content: center;
    height: 100%; box-sizing: border-box; padding: 0 8px;
    color: #dce4e7; font: 16px/18px "Segoe UI", "Microsoft JhengHei UI", sans-serif;
    text-align: center; overflow-wrap: anywhere;
  }
  .flow-copy .detail { color: #c2d0d2; font-size: 14px; }
  .hub .flow-copy > :first-child, .decision .flow-copy > * { font-weight: 600; }
  .goal .flow-copy > :first-child { color: #f0ce91; font-weight: 600; }
  .labels .flow-copy { padding: 0; color: #c2d0d2; font-size: 14px; line-height: 16px; }
  .flow-label {
    box-sizing: border-box; min-height: 24px; padding: 3px 7px;
    border: 1px solid #486169; border-radius: 12px; background: #15222a;
  }
`;

const flowBoxes = /(<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"[^>]*\/>)(\s*(?:<text\b[^>]*>[^<]*<\/text>\s*)+)/g;

function flowRows(drawing) {
  const nodeStart = drawing.indexOf('<g class="nodes">');
  const boxes = Array.from(drawing.matchAll(flowBoxes), box => {
    const top = Number(box[3]);
    const height = Number(box[5]);
    const lines = [...box[6].matchAll(/<text\b/g)].length;
    const minHeight = box.index < nodeStart ? height : Math.max(height, 38 + 22 * lines);
    return { top, bottom: top + height, scale: minHeight / height };
  }).sort((a, b) => a.top - b.top);

  // Keep boxes sharing a vertical band aligned, and take the extra room from the gaps.
  const rows = [];
  for (const box of boxes) {
    const last = rows.at(-1);
    if (last && box.top <= last.bottom) {
      last.bottom = Math.max(last.bottom, box.bottom);
      last.scale = Math.max(last.scale, box.scale);
    } else {
      rows.push(box);
    }
  }
  return rows;
}

function flowY(rows, y) {
  let before = 0;
  let after = 0;
  for (const { top, bottom, scale } of rows) {
    const gap = top - before;
    const shortened = Math.min(gap, Math.max(32, gap * .48));
    if (y <= top) return after + (gap ? shortened * (y - before) / gap : 0);
    after += shortened;
    if (y <= bottom) return after + (y - top) * scale;
    after += (bottom - top) * scale;
    before = bottom;
  }
  return after + y - before;
}

// Keep the source connectors aligned and wrap longer translations inside each box.
function layoutFlowchart(svg) {
  const [header, drawing] = svg.split('</defs>');
  const intrinsicWidth = /(<svg\b[^>]*\bwidth=")(\d+)"/;
  const translatedWidth = Number(header.match(intrinsicWidth)[2]);
  const viewBox = /(<svg\b[^>]*\bviewBox="0 0 )(\d+) (\d+)/;
  const [, , baseWidth, baseHeight] = header.match(viewBox);
  const originalWidth = Number(baseWidth);
  if (translatedWidth === originalWidth) return svg;
  const width = Math.min(translatedWidth, 1264, Math.round(originalWidth * 1.5));
  const rows = flowRows(drawing);
  const scaleX = x => Number((Number(x) * width / originalWidth).toFixed(3));
  const scaleY = y => Number(flowY(rows, Number(y)).toFixed(3));
  const height = Math.ceil(scaleY(baseHeight));
  const positioned = drawing.replace(/<(?:rect|path|g)\b[^>]*>/g, tag => tag
    .replace(/\b(x|width)="(-?[\d.]+)"/g, (_, attr, x) => `${attr}="${scaleX(x)}"`)
    .replace(/\by="([\d.]+)" width="([\d.]+)" height="([\d.]+)"/g, (_, y, boxWidth, boxHeight) =>
      `y="${scaleY(y)}" width="${boxWidth}" height="${(scaleY(Number(y) + Number(boxHeight)) - scaleY(y)).toFixed(3)}"`)
    .replace(/translate\((-?[\d.]+) /g, (_, x) => `translate(${scaleX(x)} `)
    // All connectors use absolute M/H/V commands.
    .replace(/\bd="([^"]+)"/g, (_, path) => 'd="' +
      path.replace(/M\s*(-?[\d.]+)\s+(-?[\d.]+)/g, (_, x, y) => `M${scaleX(x)} ${scaleY(y)}`)
        .replace(/([HV])\s*(-?[\d.]+)/g, (_, command, value) =>
          command + (command === 'H' ? scaleX(value) : scaleY(value))) + '"'));
  const [labels, nodes] = positioned.split('<g class="nodes">');
  function wrapBoxes(layer, isLabel) {
    return layer.replace(flowBoxes, (_, rect, x, y, width, height, texts) => {
      const lines = texts.trim().replace(/<text\b([^>]*)>([^<]*)<\/text>/g, (_, attrs, text) =>
        (attrs.includes('class="detail"') ? '<div class="detail">' : '<div>') + text + '</div>');
      const copyWidth = isLabel ? Math.max(100, Number(width)) : Number(width);
      const copyHeight = isLabel ? Math.max(80, Number(height)) : Number(height);
      const left = Number(x) + (Number(width) - copyWidth) / 2;
      const top = Number(y) + (Number(height) - copyHeight) / 2;
      const copy = isLabel ? `<div class="flow-label">${lines}</div>` : lines;
      return (isLabel ? '' : rect) + `<foreignObject x="${left}" y="${top}" width="${copyWidth}" height="${copyHeight}">` +
        `<div xmlns="http://www.w3.org/1999/xhtml" class="flow-copy">${copy}</div></foreignObject>`;
    });
  }
  return header.replace(intrinsicWidth, (_, start) => start + width + '"')
    .replace(/(<svg\b[^>]*\bheight=")\d+"/, (_, start) => start + height + '"')
    .replace(viewBox, (_, start) => start + width + ' ' + height)
    .replace('</style>', flowTextStyles + '</style>') +
    '</defs>' + wrapBoxes(labels, true) + '<g class="nodes">' + wrapBoxes(nodes, false);
}

function render(text, file, locale, menu, directory = locale.code) {
  const defaultEncode = defaultFormat[extname(file)];
  const result = text.replace(/\{\{t:([\w.-]+)(?:\|(\w+))?\}\}/g, (_, key, format) => {
    if (format && !Object.hasOwn(formats, format)) throw new Error(`Unknown locale format ${format} in ${file}`);
    const encode = format ? formats[format] : defaultEncode;
    if (!encode) throw new Error(`Unsupported template file ${file}`);
    return encode(messageFor(locale, key, file));
  });
  if (/\{\{t:/.test(result)) throw new Error(`Invalid locale reference in ${file}`);
  const content = result.replaceAll('{{site:assets}}', directory ? '../' : '')
    .replaceAll('{{site:game-version}}', gameVersion)
    .replace('{{site:author}}', siteAuthor)
    .replace('{{site:alternate-links}}', alternateLinks)
    .replace('{{site:language-menu}}', () => menu)
    .replace('{{site:footer-credit}}', () => footerCredit(locale))
    .replace('{{site:map-image-revisions}}', () => mapImageRevisions)
    .replace(/\{\{rev:([\w./-]+)\}\}/g, (_, asset) => {
      const revision = assetRevisions.get(asset) ?? assetRevisions.get(locale.code + '/' + asset);
      if (!revision) throw new Error(`Unknown cached asset ${asset} in ${file}`);
      return revision;
    });
  return extname(file) === '.svg' && content.includes('class="paths"') ? layoutFlowchart(content) : content;
}

const siteScript = join('scripts', 'site.js');
const sitePath = webPath(siteScript);
const scriptBindings = {
  'scripts/guide-details.js': ['guideDetails'],
  'scripts/guide.js': ['mountUnderkeepGuide'],
  'scripts/map.js': ['mountUnderkeepAtlas', 'registerUnderkeepMap', 'underkeepMapArt',
    'underkeepLockedChestLootRule', 'underkeepUrnLoot']
};
// Both consumers of map names can share translation slots with their own data.
// Scope the guide copy locally so classic preview scripts also load in either order.
const names = join('scripts', 'data', 'map-names.js');
const mapNames = sourceByPath.get(names);
sourceByPath.delete(names);
const points = join('scripts', 'data', 'guide', 'map-points.js');
sourceByPath.set(points, '{\n' + mapNames + '\nguideDetails.addData({ mapNames: underkeepMapNames });\n}\n' + sourceByPath.get(points));
const mapScript = join('scripts', 'map.js');
const puzzles = join('scripts', 'data', 'map-puzzles.js');
sourceByPath.set(mapScript, mapNames + '\n' + sourceByPath.get(mapScript) + '\n' + sourceByPath.get(puzzles));
sourceByPath.delete(puzzles);
const bundledViews = new Map();
let mapArt;
if (esbuild) {
  // Map art is shared across languages. Append it after separating translations.
  const artFile = join('scripts', 'map-art.js');
  mapArt = sourceByPath.get(artFile);
  sourceByPath.delete(artFile);
  for (const page of ['map', 'guide']) {
    const file = join('views', page + '.html');
    bundledViews.set('scripts/' + page + '.js', { file, html: sourceByPath.get(file) });
    sourceByPath.delete(file);
  }
}
const framePath = join('images', 'flowchart-frame.svg.inc');
const flowchartFrame = sourceByPath.get(framePath).trimEnd();
sourceByPath.delete(framePath);
const indexTemplate = sourceByPath.get('index.html');
const cacheWorker = sourceByPath.get('shared-cache.js');
const bundleTemplate = sourceByPath.get(siteScript);
sourceByPath.delete('index.html');
sourceByPath.delete('shared-cache.js');
sourceByPath.delete(siteScript);

const localizedTemplates = [];
const sharedAssets = [];
const localizedPacks = [];
const sharedScripts = [];
const translationPath = path => path.replace(/\.js$/, '.bin');
function separateScript(template, path) {
  return scriptLocalizer.separateTranslations(template, path, locales, (locale, key, type) => {
    const value = messageFor(locale, key, path);
    if (type === 'json') return JSON.parse(value);
    if (type === 'length') return value.length;
    return type === 're' ? formats.re(value) : value;
  });
}

// The Builder has checked the previous output and limited the changed sources.
// A changed chart also invalidates the revision URLs embedded in its view.
// Bundled HTML shares its script's translation pack, so check both templates.
function unchanged(template) {
  if (!template || template.includes('{{site:footer-credit}}')) return false;
  for (const [, name] of template.matchAll(/\{\{rev:([\w./-]+)\}\}/g)) {
    if (!assetRevisions.has(name) || assetRevisions.get(name) !== reuse.revisions[name]) return false;
  }
  if (!edited.length) return true;
  for (const [, key] of template.matchAll(/\{\{t:([\w.-]+)/g)) {
    if (changedMessages.has(key) || edited.some(locale => !locale.messages.has(key))) return false;
  }
  return true;
}

function keepAsset(name) {
  const revision = reuse.revisions[name];
  if (!revision) throw new Error('Missing cached asset ' + name);
  assetRevisions.set(name, revision);
  const file = join(...name.split('/'));
  if (previousCompiles[file]) nextCompiles.set(file, previousCompiles[file]);
}

const localizedPaths = [];
for (const [relativePath, text] of sourceByPath) {
  const path = webPath(relativePath);
  const bundled = esbuild && extname(path) === '.js' && !sharedTemplates.has(path);
  const view = bundledViews.get(path);
  const localized = !sharedTemplates.has(path) && extname(path) !== '.svg' && !bundled;
  if (localized) localizedPaths.push(path);
  if (bundled) sharedScripts.push(path);
  if (reuse && !localEdit && !reuse.changes.includes('src/' + path) && unchanged(text)
      && (!view || unchanged(view.html)) && (relativePath !== mapScript || !mapArt || unchanged(mapArt))
      && (!text.includes('{{site:flowchart-frame}}') || unchanged(flowchartFrame))) {
    if (!localized && extname(path) !== '.svg') keepAsset(path);
    if (!sharedTemplates.has(path)) {
      for (const { code } of locales) {
        const name = code + '/' + (bundled ? translationPath(path) : path);
        if (!bundled || reuse.revisions[name]) keepAsset(name);
      }
    }
    continue;
  }
  if (sharedTemplates.has(path)) {
    if (text.includes('{{t:')) throw new Error('Shared asset contains a translation: ' + relativePath);
    sharedAssets.push([relativePath, render(text, relativePath, rootLocale, '', '')]);
  } else if (extname(relativePath) === '.svg') {
    for (const locale of active) {
      const file = join(locale.code, relativePath);
      addCachedAsset(file, Buffer.from(render(text.replace('{{site:flowchart-frame}}', () => flowchartFrame), relativePath, locale, '')));
    }
  } else {
    const template = path.startsWith('scripts/data/guide/')
      ? text.replace(/"english":"(?:[^"\\]|\\.)*",/g, '')
        .replace(/"(images\/[\w./-]+\.webp)"/g, (_, asset) => `"${asset}?v={{rev:${asset}}}"`)
      : text;
    if (bundled) {
      const { script, translations } = separateScript(template, path);
      const body = relativePath === mapScript ? script + '\n' + mapArt : script;
      const shared = scriptLocalizer.scriptFactory(body, path, scriptBindings[path]);
      sharedAssets.push([relativePath, render(shared, relativePath, rootLocale, '', '')]);
      if (view || translations) locales.forEach((locale, index) => {
        const data = translations?.[index] ?? [];
        const payload = view ? { template: render(view.html, view.file, locale, ''), translations: data } : data;
        localizedPacks.push([join(locale.code, translationPath(path)), JSON.stringify(payload)]);
      });
    } else {
      localizedTemplates.push([relativePath, template]);
    }
  }
}

// Fingerprint the compiled bytes before generating the references to them.
const localizedAssets = active.flatMap(locale => localizedTemplates.map(([file, text]) =>
  [join(locale.code, file), render(text, file, locale, '')]));
const pending = archive && esbuild ? [] : null;
await Promise.all([
  mapBatches([...sharedAssets, ...localizedAssets], async ([file, text]) => {
    const content = await compile(file, text, pending);
    if (content) addCachedAsset(file, content);
  }),
  mapBatches(localizedPacks, async ([file, json]) => {
    // Leave HTTP content encoding to the host. These packs contain gzip-compressed JSON.
    addCachedAsset(file, await compress(json, { level: 9 }));
  })
]);
if (pending?.length) {
  const scripts = pending.map(item => item.code);
  // Starting worker threads for a small incremental build costs more than it saves.
  const results = scripts.length < 8 ? scripts.map(stringOptimizer.poolStrings)
    : await (await import('./parallel-strings.mjs')).optimize(scripts);
  pending.forEach(({ file, input }, index) => {
    const content = Buffer.from(results[index]);
    nextCompiles.set(file, [input, digest(content)]);
    addCachedAsset(file, content);
  });
}

let siteTranslations;
if (esbuild) {
  // Each index only stores the pack hashes in the same order as this shared manifest.
  sharedScripts.push('scripts/gunzip.js');
  sharedScripts.sort();
  const bindingMarker = '/* underkeep site bindings */';
  const source = bundleTemplate
    .replace('{{site:config}}', "JSON.parse(document.getElementById('underkeep-site-config').textContent)")
    .replace('{{site:root-path}}', '../')
    .replace('{{site:script-bindings}}', bindingMarker)
    .replace('{{site:shared-script-revisions}}', () => revisionTable(sharedScripts.map(path => [path, assetRevisions.get(path)])));
  const { script, translations } = separateScript(source, sitePath);
  siteTranslations = translations;
  const bindings = 'let ' + Object.values(scriptBindings).flat().join(',') + ';\n' +
    'const ' + scriptLocalizer.localeValuesBinding + ' = unpackUnderkeepTranslations(underkeepSiteConfig.translations ?? []);';
  const shared = render(script.replace(bindingMarker, () => bindings), siteScript, rootLocale, '', '');
  addCachedAsset(siteScript, await compile(siteScript, shared));
}

// Plain pages can share a language menu even when the other locale's scripts
// are untouched. Remember just the strings the HTML renderer actually reads.
const pages = archive && !esbuild ? Object.create(null) : null;
function indexFor(locale, directory, script, config) {
  const revision = assetRevisions.get(script);
  const src = posix.relative(directory, script) + '?v=' + revision;
  const settings = esbuild
    ? '<script id="underkeep-site-config" type="application/json">' +
      JSON.stringify(config).replaceAll('<', '\\u003c') + '</script>\n'
    : '';
  const bootstrap = settings + '<script defer src="' + src + '"></script>';
  const menu = languageMenu(locale, directory);
  if (pages) {
    const { code, messages } = locale;
    const used = pages[code] ??= Object.create(null);
    const get = key => (used[key] = messages.get(key));
    get('site.language-name');
    get('site.language-switcher');
    locale = { code, messages: { get, has: key => get(key) !== undefined } };
  }
  const page = render(indexTemplate, 'index.html', locale, menu, directory);
  return Buffer.from(page.replace('{{site:bootstrap}}', () => bootstrap));
}

await Promise.all(locales.map(async (locale, index) => {
  const entries = localizedPaths.map(path => [path, assetRevisions.get(locale.code + '/' + path)]);
  const config = {
    locale: locale.code,
    xpAmount: locale.messages.get('site.xp-amount') ?? '{n} XP',
    revisions: Object.fromEntries(entries),
    packs: esbuild ? sharedScripts.map(path => assetRevisions.get(locale.code + '/' + translationPath(path))) : undefined,
    translations: siteTranslations?.[index]
  };
  const scriptPath = esbuild ? sitePath : locale.code + '/' + sitePath;
  if (!esbuild && (!localEdit || changedLocales.has(locale.code))) {
    const script = render(bundleTemplate, siteScript, locale, '')
      .replace('{{site:config}}', () => JSON.stringify(config))
      .replace('{{site:root-path}}', '../../')
      .replace('{{site:script-bindings}}', '')
      .replace('{{site:shared-script-revisions}}', () => JSON.stringify({ 'scripts/map-art.js': assetRevisions.get('scripts/map-art.js') }));
    addCachedAsset(join(locale.code, siteScript), await compile(scriptPath, script));
  }
  files.set(join(locale.code, 'index.html'), indexFor(locale, locale.code, scriptPath, config));
  if (locale === rootLocale) files.set('index.html', indexFor(locale, '', scriptPath, config));
}));
files.set('shared-cache.js', await compile('shared-cache.js', cacheWorker.replace('{{site:asset-revisions}}', () => revisionTable(assetRevisions))));
const verificationFile = 'google2bb38367b58a7b42.html';
files.set(verificationFile, await readFile(join(root, verificationFile)));

if (values.serve) {
  const { servePreview } = await import('./preview.mjs');
  servePreview(new Map([...files].map(([file, content]) => [webPath(file), content])), values.open);
} else {
  if (!archive) await writeOutput();
  if (esbuild) {
    const manifest = revisionTable(nextCompiles);
    if (manifest !== cacheSource) {
      await mkdir(dirname(compileCache), { recursive: true });
      const temporary = compileCache + '.' + process.pid + '.tmp';
      await writeFile(temporary, manifest);
      await rename(temporary, compileCache);
    }
    if (!archive) console.log(`Compiled ${compiled} JS/CSS files, reused ${verifiedOutputs.size} matching outputs.`);
  }
  if (archive) {
    // A manifest with [relative path, byte length] pairs, followed by the buffers
    // in that order. Python validates the complete result before publication.
    const entries = Array.from(files, ([name, bytes]) => [webPath(name), bytes.length]);
    process.stdout.write(JSON.stringify({ entries, pages }) + '\n');
    process.stdout.write(Buffer.concat([...files.values()]));
  } else {
    const elapsed = ((performance.now() - start) / 1000).toFixed(1);
    console.log(`Built ${locales.map(locale => locale.code).join(', ')} in dist/ (${files.size} files, ${elapsed}s).`);
  }
}

async function writeOutput() {
  const previousOutput = await lstat(output).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  if (previousOutput && !previousOutput.isDirectory()) throw new Error('Expected dist/ to be a directory');
  await mkdir(output, { recursive: true });
  const directories = new Set();
  for (const file of files.keys()) {
    for (let dir = dirname(file); dir !== '.' && !directories.has(dir); dir = dirname(dir)) directories.add(dir);
  }
  const existing = new Set();
  async function cleanDirectory(dir) {
    const entries = await readdir(join(output, dir), { withFileTypes: true });
    await Promise.all(entries.map(async entry => {
      const file = join(dir, entry.name);
      if (entry.isDirectory() && directories.has(file)) {
        directories.delete(file);
        await cleanDirectory(file);
      } else if (entry.isFile() && files.has(file)) existing.add(file);
      else {
        const target = resolve(output, file);
        if (!target.startsWith(output + sep)) throw new Error('Unexpected output path: ' + target);
        await rm(target, { recursive: entry.isDirectory(), force: true });
      }
    }));
  }
  if (previousOutput) await cleanDirectory('.');
  await mapBatches([...directories], dir => mkdir(join(output, dir), { recursive: true }));
  await mapBatches([...files], async ([file, content]) => {
    const destination = join(output, file);
    if (existing.has(file) && (verifiedOutputs.has(file) || (await readFile(destination)).equals(content))) return;
    await writeFile(destination, content);
  });
}
