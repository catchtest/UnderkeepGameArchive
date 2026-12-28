import { parse } from 'acorn';
import { applyEdits, visit } from './script-ast.mjs';

const reference = /\{\{t:([\w.-]+)(?:\|(\w+))?\}\}/g;
const markerPrefix = '__underkeepIntl';
const marker = /__underkeepIntl(\d+)__/g;
export const localeValuesBinding = 'underkeepLocaleValues';

function pack(messages) {
  const unique = [];
  const indexes = new Map();
  const refs = messages.map(message => {
    const key = JSON.stringify(message);
    if (!indexes.has(key)) {
      indexes.set(key, unique.length);
      unique.push(message);
    }
    return indexes.get(key);
  });
  if (unique.length === messages.length) return messages;
  const compact = { values: unique, refs };
  return Buffer.byteLength(JSON.stringify(compact)) < Buffer.byteLength(JSON.stringify(messages)) ? compact : messages;
}

export function separateTranslations(source, path, languages, readMessage) {
  if (source.includes(markerPrefix) || source.includes(localeValuesBinding)) throw new Error('Reserved localization name in ' + path);

  // Mark the references before parsing so literal keys, escapes, and regex
  // patterns can be replaced according to their JavaScript syntax.
  const references = [];
  const template = source.replace(reference, (_, key, format) => {
    const id = markerPrefix + references.length + '__';
    references.push({ key, format });
    switch (format) {
      case 'key':
      case 'member':
        return '[' + id + ']';
      case undefined:
      case 'sq':
      case 're':
      case 'pattern':
      case 'json':
      case 'length':
        return id;
      default:
        throw new Error('Unsupported shared script translation format ' + format + ' in ' + path);
    }
  });
  if (!references.length) return { script: source };

  const translations = languages.map(() => []);
  const slots = new Map();
  const expressions = new Map();
  let replaced = 0;

  function valueAt(id) {
    replaced++;
    const { key, format } = references[id];
    const type = ['json', 'length', 're'].includes(format) ? format : 'text';
    const referenceKey = type + ':' + key;
    if (expressions.has(referenceKey)) return expressions.get(referenceKey);

    const localized = languages.map(language => readMessage(language, key, type));
    const comparable = type === 'json' ? localized.map(value => JSON.stringify(value)) : localized;
    if (comparable.every(value => value === comparable[0])) {
      const literal = type === 'json' ? '(' + comparable[0] + ')' : JSON.stringify(comparable[0]);
      expressions.set(referenceKey, literal);
      return literal;
    }

    const vector = JSON.stringify(localized);
    let slot = slots.get(vector);
    if (slot === undefined) {
      slot = slots.size;
      slots.set(vector, slot);
      localized.forEach((value, index) => translations[index].push(value));
    }
    const access = localeValuesBinding + '[' + slot + ']';
    const value = type === 'json' ? 'structuredClone(' + access + ')' : access;
    expressions.set(referenceKey, value);
    return value;
  }

  function expression(value) {
    const parts = [];
    let start = 0;
    for (const match of value.matchAll(marker)) {
      if (match.index > start) parts.push(JSON.stringify(value.slice(start, match.index)));
      parts.push(valueAt(match[1]));
      start = match.index + match[0].length;
    }
    if (!parts.length) return;
    if (start < value.length) parts.push(JSON.stringify(value.slice(start)));
    return parts.length === 1 ? parts[0] : '(' + parts.join('+') + ')';
  }

  function replacement(node, parent) {
    if (node.type === 'Identifier' && node.name.startsWith(markerPrefix)) {
      return expression(node.name);
    }
    if (node.type !== 'Literal') return;
    if (node.regex) {
      const pattern = expression(node.regex.pattern);
      if (pattern) return '(new RegExp(' + pattern + ',' + JSON.stringify(node.regex.flags) + '))';
    }
    if (typeof node.value !== 'string') return;
    const text = expression(node.value);
    if (text === undefined) return;
    if (parent?.key === node && !parent.computed) return '[' + text + ']';
    return text;
  }

  const tree = parse(template, { ecmaVersion: 'latest' });
  const edits = [];
  visit(tree, (node, parent) => {
    const text = replacement(node, parent);
    if (text !== undefined) edits.push({ start: node.start, end: node.end, text });
  });
  if (replaced !== references.length) throw new Error('Unsupported translation reference in ' + path);
  return { script: applyEdits(template, edits), translations: slots.size ? translations.map(pack) : undefined };
}

export function scriptFactory(script, path, bindings = []) {
  // Copy the script's public bindings into the entry script's shared scope.
  const body = bindings.length
    ? '[' + bindings.join(',') + '] = (() => {\n' + script + '\nreturn [' + bindings.join(',') + '];\n})();'
    : script;
  return 'underkeepScriptFactories.set(' + JSON.stringify(path) + ', ' + localeValuesBinding + ' => {\n' + body + '\n});\n';
}
