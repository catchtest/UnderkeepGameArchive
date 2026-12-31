// Node renderers inject their installed esbuild and keep control of their I/O.
async function compile(esbuild, request) {
  const { kind, code, filename, entry, format, globalName, resolveDir, trim = true } = request;
  const options = {
    charset: 'utf8',
    target: 'esnext',
    legalComments: 'none',
    minifyWhitespace: true,
    minifySyntax: true,
    minifyIdentifiers: kind === 'js',
    format: format ?? undefined,
    globalName: globalName ?? undefined,
    ...request.options,
  };
  let result;
  if (entry || resolveDir) {
    const input = entry
      ? { entryPoints: [entry], platform: 'browser' }
      : { stdin: { contents: code, resolveDir } };
    const build = await esbuild.build({ ...options, ...input, bundle: true, write: false });
    result = build.outputFiles[0].text;
  } else {
    const transform = await esbuild.transform(code, { ...options, loader: kind, sourcefile: filename || undefined });
    result = transform.code;
  }
  return trim ? result.trimEnd() : result;
}

function compilerRecipe() {
  const { createHash } = require('node:crypto');
  const source = require('node:fs').readFileSync(__filename, 'utf8').replaceAll('\r\n', '\n');
  return createHash('sha256').update(source).digest('hex');
}

module.exports = { compile, compilerRecipe };

async function serve() {
  const readline = require('node:readline');
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    try {
      const request = JSON.parse(line);
      const code = await compile(require(request.packagePath), request);
      process.stdout.write(JSON.stringify({ code }) + '\n');
    } catch (error) {
      process.stdout.write(JSON.stringify({ error: String(error.message || error) }) + '\n');
    }
  }
}

if (require.main === module) serve();
