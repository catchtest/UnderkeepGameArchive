import { readdir, readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createContext, runInContext } from 'node:vm';

const root = fileURLToPath(new URL('../../../', import.meta.url));
const source = join(root, 'src');
const cjkLocales = ['zh-TW', 'zh-CN', 'ja'];
const token = /\{\{t:([\w.-]+)(?:\|\w+)?\}\}/g;

async function headingTemplates(sources) {
  const readSource = path => sources ? sources.get(path) : readFile(join(source, path), 'utf8');
  const guide = {};
  const context = createContext({
    window: {},
    guideDetails: {
      data: { combatStatuses: {} },
      addData(data) { Object.assign(guide, data); }
    }
  });

  // Keep the translation keys in display strings while loading the site's data.
  // Map link indexes and linked-item metadata also interpolate non-string values.
  async function loadScript(path) {
    const script = await readSource(path);
    const code = script.replace(/\{\{t:([\w.-]+)\|(key|member|length|json)\}\}/g, (_, key, format) => {
      const name = JSON.stringify('{{t:' + key + '}}');
      if (format === 'key') return name;
      if (format === 'member') return '[' + name + ']';
      return format === 'length' ? '0' : '[]';
    });
    runInContext(code, context, { filename: path });
  }

  const scripts = 'scripts';
  for (const file of ['items', 'enemies', 'quests', 'characters', 'catalog']) {
    await loadScript(join(scripts, 'data', 'guide', file + '.js'));
  }
  const headings = ['items', 'enemies', 'quests', 'races', 'classes', 'skills', 'shops', 'recipes']
    .flatMap(group => guide[group].map(record => record.name));

  await loadScript(join(scripts, 'map.js'));
  const mapsDir = join(scripts, 'data', 'maps');
  for (const name of await readdir(join(source, mapsDir))) {
    if (name.endsWith('.js')) await loadScript(join(mapsDir, name));
  }
  for (const map of runInContext('underkeepMaps', context).values()) {
    for (const point of map.markers) {
      if (point.type === 'location') headings.push(point.title);
    }
  }

  const [index, guideView, walkthrough] = await Promise.all(
    ['index.html', join('views', 'guide.html'), join('views', 'walkthrough.html')].map(readSource)
  );
  headings.push(index.match(/<h2 id="game-info-title">([^<]+)</)[1]);
  for (const [, title] of index.matchAll(/\bdata-title="([^"]+)"/g)) headings.push(title);
  headings.push(guideView.match(/<h2 id="levels-title">([^<]+)</)[1]);
  for (const [, title] of walkthrough.matchAll(/class="(?:banner|flow-heading)">\s*<h[12]\b[^>]*>([^<]+)</g)) headings.push(title);
  const charts = walkthrough.slice(walkthrough.indexOf('id="side-quest-charts"'));
  for (const [, title] of charts.matchAll(/<h3\b[^>]*>([^<]+)</g)) headings.push(title);
  headings.push('{{t:guide.ui.face-gallery}}');
  return headings;
}

async function readMessages(code) {
  const directory = join(root, 'locales', code);
  const files = (await readdir(directory)).filter(name => name.endsWith('.json'));
  const catalogs = await Promise.all(files.map(async file => JSON.parse(await readFile(join(directory, file), 'utf8'))));
  return new Map(catalogs.flatMap(Object.entries));
}

export async function readHeadingCharacters(codes = cjkLocales, messagesByCode = new Map(), sources) {
  const templates = await headingTemplates(sources);
  const entries = await Promise.all(codes.map(async code => {
    const messages = messagesByCode.get(code) ?? await readMessages(code);
    function message(key) {
      if (!messages.has(key)) throw new Error(`Missing ${code} heading text for ${key}`);
      return messages.get(key);
    }
    const titles = templates.map(title => title.replace(token, (_, key) => message(key)));
    for (const group of ['common.race', 'common.class']) {
      titles.push(message('guide.ui.show-character-panels').replace('{group}', () => message(group)));
    }
    return [code, [...new Set(titles.join(''))].sort().join('')];
  }));
  return Object.fromEntries(entries);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  console.log(JSON.stringify(await readHeadingCharacters()));
}
