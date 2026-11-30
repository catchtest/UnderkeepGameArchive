import { brotliCompressSync, constants, gzipSync } from 'node:zlib';
import { parse, version } from 'acorn';

export { version as parserVersion };

const identifierCharacters = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ$_';
const identifierPart = /[$\p{ID_Continue}\u200C\u200D]/u;
const parseOptions = { ecmaVersion: 'latest' };
const isDirective = node => node.type === 'ExpressionStatement' && node.directive !== undefined;
const brotliOptions = { params: { [constants.BROTLI_PARAM_QUALITY]: 5 } };
const minRepeats = [2, 5, 10, 20];
const maxTransferGrowth = 1.01;

function visit(node, callback, parent, grandparent) {
  callback(node, parent, grandparent);
  for (const value of Object.values(node)) {
    if (Array.isArray(value)) {
      for (const child of value) {
        if (child?.type) visit(child, callback, node, parent);
      }
    } else if (value?.type) {
      visit(value, callback, node, parent);
    }
  }
}

function* aliases(identifiers) {
  function* names(prefix, length) {
    if (length === 0) {
      if (!identifiers.has(prefix)) yield prefix;
      return;
    }
    for (const character of identifierCharacters) yield* names(prefix + character, length - 1);
  }

  yield* names('', 1);
  // The dollar prefix keeps longer aliases clear of JavaScript keywords.
  for (let length = 1; ; length++) yield* names('$', length);
}

function stringUses(code, nodes) {
  const uses = new Map();
  for (const root of nodes) visit(root, (node, parent, grandparent) => {
    let value;
    if (node.type === 'Literal' && typeof node.value === 'string') value = node.value;
    else if (node.type === 'TemplateLiteral' && node.expressions.length === 0 && parent?.quasi !== node) {
      value = node.quasis[0].value.cooked;
    } else return;

    if (parent && (isDirective(parent) || parent.operator === 'delete')) return;
    const key = parent?.key === node && !parent.computed;
    if (key && (grandparent?.type !== 'ObjectExpression' || value === '__proto__')) return;

    const literal = code.slice(node.start, node.end);
    const bytes = Buffer.byteLength(literal);
    const before = key ? '[' : identifierPart.test(code.charAt(node.start - 1)) ? ' ' : '';
    const after = key ? ']' : identifierPart.test(code.charAt(node.end)) ? ' ' : '';
    const use = { start: node.start, end: node.end, bytes, literal, before, after };
    if (!uses.has(value)) uses.set(value, []);
    uses.get(value).push(use);
  });
  return uses;
}

function findPool(code, nodes, { start, end, prefix = '', body = '', suffix = '' }) {
  const candidates = [];
  for (const uses of stringUses(code, nodes).values()) {
    if (uses.length < 2) continue;
    const shortest = uses.reduce((best, use) => use.bytes < best.bytes ? use : best);
    const bytes = uses.reduce((total, use) => total + use.bytes - use.before.length - use.after.length, 0);
    const gain = bytes - shortest.bytes - uses.length - 3;
    if (gain > 0) candidates.push({ uses, shortest, gain });
  }
  candidates.sort((a, b) => b.gain - a.gain);
  return { candidates, start, end, prefix, body, suffix };
}

function poolEdits({ candidates, start, end, prefix, body, suffix }, identifiers, repeats) {
  const names = aliases(identifiers);
  let name = names.next().value;
  let savings = 0;
  const declarations = [];
  const replacements = [];
  for (const { uses, shortest, gain } of candidates) {
    if (uses.length < repeats || (repeats > 2 && shortest.bytes < 8)) continue;
    const net = gain - (name.length - 1) * (uses.length + 1);
    if (net <= 0) continue;
    savings += net;
    declarations.push(name + '=' + shortest.literal);
    for (const use of uses) {
      replacements.push({ start: use.start, end: use.end, text: use.before + name + use.after });
    }
    name = names.next().value;
  }

  if (savings <= prefix.length + body.length + suffix.length + 'const '.length) return [];
  replacements.push({ start, end: start, text: prefix + 'const ' + declarations.join(',') + ';' + body });
  if (suffix) replacements.push({ start: end, end, text: suffix });
  return replacements;
}

function functionBody(call) {
  if (call?.type !== 'CallExpression') return;
  const { callee } = call;
  if (callee.type === 'ArrowFunctionExpression' || callee.type === 'FunctionExpression') return callee.body;
}

function applyEdits(code, edits) {
  edits.sort((a, b) => a.start - b.start || a.end - b.end);
  const output = [];
  let cursor = 0;
  for (const { start, end, text } of edits) {
    output.push(code.slice(cursor, start), text);
    cursor = end;
  }
  return output.join('') + code.slice(cursor);
}

export function poolStrings(code) {
  const script = parse(code, parseOptions);
  const identifiers = new Set();
  let dynamicScope = false;
  visit(script, node => {
    if (node.type === 'Identifier') identifiers.add(node.name);
    if (node.type === 'WithStatement' || (node.type === 'CallExpression' && node.callee.name === 'eval')) {
      dynamicScope = true;
    }
  });
  if (dynamicScope) return code;

  const pools = [];
  function addPool(nodes, range) {
    const pool = findPool(code, nodes, range);
    if (pool.candidates.length) pools.push(pool);
  }
  function poolBlock(block) {
    if (block?.type !== 'BlockStatement') return;
    const first = block.body.find(node => !isDirective(node));
    if (first) addPool(block.body, { start: first.start });
  }

  // Classic scripts share global bindings. Reuse local scopes or wrap expressions
  // so separately loaded scripts can use the same short aliases independently.
  for (const statement of script.body) {
    if (statement.type === 'BlockStatement' || statement.type === 'FunctionDeclaration') {
      poolBlock(statement.type === 'BlockStatement' ? statement : statement.body);
    } else if (statement.type === 'VariableDeclaration') {
      for (const { init } of statement.declarations) {
        if (init?.type === 'ObjectExpression' || init?.type === 'ArrayExpression') {
          addPool([init], { start: init.start, end: init.end, prefix: '(()=>{', body: 'return ', suffix: '})()' });
        } else {
          poolBlock(functionBody(init));
        }
      }
    } else if (statement.type === 'ExpressionStatement' && !isDirective(statement)) {
      const body = functionBody(statement.expression);
      if (body?.type === 'BlockStatement') poolBlock(body);
      else addPool([statement], { start: statement.start, end: statement.end, prefix: '{', suffix: '}' });
    }
  }

  // Compression already handles many repeats. Limit the transfer cost of
  // shorter source by falling back to strings that recur more frequently.
  let gzipLimit, brotliLimit;
  let previous;
  for (const repeats of minRepeats) {
    const edits = pools.flatMap(pool => poolEdits(pool, identifiers, repeats));
    if (!edits.length) break;
    const candidate = applyEdits(code, edits);
    if (candidate === previous) continue;
    previous = candidate;
    gzipLimit ??= gzipSync(code).length * maxTransferGrowth;
    if (gzipSync(candidate).length > gzipLimit) continue;
    brotliLimit ??= brotliCompressSync(code, brotliOptions).length * maxTransferGrowth;
    if (brotliCompressSync(candidate, brotliOptions).length <= brotliLimit) return candidate;
  }
  return code;
}
