const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawnSync } = require('node:child_process');
const test = require('node:test');

const root = path.resolve(__dirname, '..');
const output = path.join(root, 'dist-preview');
const script = path.join(root, 'scripts', 'build-preview.mjs');
const build = (cwd = root) => execFileSync(process.execPath,
  [path.join(cwd, 'scripts', 'build-preview.mjs')], { cwd, encoding: 'utf8' });
const files = (dir) => fs.readdirSync(dir, { withFileTypes: true })
  .flatMap(e => e.isDirectory()
    ? files(path.join(dir, e.name)).map(p => path.join(e.name, p))
    : [e.name]);
const sitemapRoutes = (dir) => [...fs.readFileSync(path.join(dir, 'sitemap.xml'), 'utf8')
  .matchAll(/<loc>(.*?)<\/loc>/g)].map(([, u]) => {
    const parsed = new URL(u);
    assert.equal(parsed.hostname, 'comextoolbox.com');
    const pathname = decodeURIComponent(parsed.pathname);
    return pathname.endsWith('/') ? pathname.slice(1) + 'index.html' : pathname.slice(1);
  });

test('build contains every sitemap page and preserves public HTML and assets', () => {
  build();
  const routes = [...new Set(sitemapRoutes(root))];
  assert.ok(routes.length > 50);
  for (const route of routes) {
    assert.ok(fs.existsSync(path.join(output, route)), route);
    assert.deepEqual(fs.readFileSync(path.join(output, route)),
      fs.readFileSync(path.join(root, route)), route);
  }
  const published = files(output);
  for (const asset of published.filter(f => !['_headers', '.comextoolbox-preview-build'].includes(f))) {
    assert.deepEqual(fs.readFileSync(path.join(output, asset)),
      fs.readFileSync(path.join(root, asset)), asset);
  }
  for (const asset of ['privacy-consent.js', 'firebase-comments.js', 'menu.js',
    'styles.css', 'tools/stylestools.css', 'blog/noticias.js',
    'blog/style.css', 'texto-speech/Texto-audio.html']) {
    assert.ok(fs.existsSync(path.join(output, asset)), asset);
  }
});

test('preview is repeatable and contains no backend, package or repository files', () => {
  build();
  for (const excluded of ['.git', '.env', 'node_modules', 'package.json',
    'firestore.rules', 'email-scraper', 'CONVERTIDOR-PDF-A-EXCEL', 'india',
    'scripts', 'tests']) {
    assert.ok(!fs.existsSync(path.join(output, excluded)), excluded);
  }
  const headers = fs.readFileSync(path.join(output, '_headers'), 'utf8');
  assert.match(headers, /X-Robots-Tag: noindex/);
  assert.match(headers, /connect-src 'self'/);
  assert.match(headers, /form-action 'self'/);
});

test('refuses to overwrite unknown output and excludes untracked files', () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'comex-preview-test-'));
  try {
    fs.mkdirSync(path.join(temp, 'scripts'));
    fs.copyFileSync(script, path.join(temp, 'scripts/build-preview.mjs'));
    for (const f of files(output).filter(f => !['_headers', '.comextoolbox-preview-build'].includes(f))) {
      const dst = path.join(temp, f);
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.copyFileSync(path.join(output, f), dst);
    }
    execFileSync('git', ['init', '-q'], { cwd: temp });
    execFileSync('git', ['add', '.'], { cwd: temp });
    fs.writeFileSync(path.join(temp, 'blog/untracked.html'), 'untracked example');
    fs.mkdirSync(path.join(temp, 'dist-preview'));
    const protectedFile = path.join(temp, 'dist-preview/keep.txt');
    fs.writeFileSync(protectedFile, 'keep');
    const failed = spawnSync(process.execPath, [path.join(temp, 'scripts/build-preview.mjs')],
      { cwd: temp, encoding: 'utf8' });
    assert.notEqual(failed.status, 0);
    assert.match(failed.stderr, /Refusing to overwrite/);
    assert.equal(fs.readFileSync(protectedFile, 'utf8'), 'keep');
    fs.rmSync(path.join(temp, 'dist-preview'), { recursive: true });
    build(temp);
    assert.ok(!fs.existsSync(path.join(temp, 'dist-preview/blog/untracked.html')));
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
});
