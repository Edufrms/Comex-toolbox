/**
 * Build the public, static ComexToolbox site for Netlify Deploy Previews.
 * Keep the GitHub Pages production workflow and existing Vite build untouched.
 */
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const output = path.join(root, 'dist-preview');
const marker = '.comextoolbox-preview-build';
const markerValue = 'comextoolbox: generated preview output\n';

// Explicit root web assets. Never copy backend sources, repo configuration,
// package manifests, dependencies, untracked data, or other root-level files.
const rootAssets = new Set([
  'index.html', 'index-en.html', 'comparador.html', 'comparador-en.html',
  'aviso-legal.html', 'privacidad.html', 'privacy.html', 'privacy-fair-agenda.html',
  'styles.css', 'home-refresh.css', 'menu.css', 'comparador.css',
  'privacy-consent.css', 'privacy-consent.js', 'menu.js', 'lucide.min.js',
  'comparador-data.js', 'comparador.js', 'firebase-comments.js', 'assistant.js',
  'fairagenda-app.png', 'robots.txt', 'sitemap.xml', 'ads.txt',
]);

const publicFolders = new Set(['tools', 'blog', 'img', 'texto-speech']);
const publicExtensions = new Set([
  '.html', '.css', '.js', '.webp', '.png', '.jpg', '.jpeg', '.gif',
  '.svg', '.ico', '.woff', '.woff2', '.ttf', '.avif',
]);

function allowed(filename) {
  const segments = filename.split('/');
  if (segments.some(s => s.startsWith('.') || s === 'node_modules' ||
    s === '__pycache__' || s === 'private' || s === 'secrets')) return false;
  if (segments.length === 1) return rootAssets.has(filename);
  return publicFolders.has(segments[0]) &&
    publicExtensions.has(path.extname(filename).toLowerCase());
}

function ensureRegularFile(filename) {
  // Reject symlinks in every component and only copy regular files.
  let current = root;
  for (const [i, segment] of filename.split('/').entries()) {
    current = path.join(current, segment);
    const st = fs.lstatSync(current);
    if (st.isSymbolicLink() || (i === filename.split('/').length - 1
      ? !st.isFile() : !st.isDirectory())) {
      throw new Error('Unsupported asset: ' + filename);
    }
  }
}

const assets = execFileSync('git', ['ls-files', '--cached', '-z'], { cwd: root })
  .toString('utf8').split('\0').filter(Boolean).filter(allowed);
for (const required of rootAssets) {
  if (!assets.includes(required)) throw new Error('Missing tracked asset: ' + required);
}
for (const asset of assets) ensureRegularFile(asset);

if (fs.existsSync(output)) {
  const st = fs.lstatSync(output);
  const markerPath = path.join(output, marker);
  if (!st.isDirectory() || st.isSymbolicLink() ||
      !fs.existsSync(markerPath) || !fs.lstatSync(markerPath).isFile() ||
      fs.lstatSync(markerPath).isSymbolicLink() ||
      fs.readFileSync(markerPath, 'utf8') !== markerValue) {
    throw new Error('Refusing to overwrite an unrecognised dist-preview directory');
  }
  // These are disposable generated artifacts from an earlier preview build.
  fs.rmSync(output, { recursive: true, force: true });
}
fs.mkdirSync(output);
fs.writeFileSync(path.join(output, marker), markerValue);
for (const asset of assets) {
  const destination = path.join(output, asset);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.copyFileSync(path.join(root, asset), destination);
}

// Preview is not a production environment: prevent browser fetch/XHR/WS
// connections to production services, and discourage indexing of previews.
// These headers are generated only for the preview publish directory.
fs.writeFileSync(path.join(output, '_headers'),
  '/*\n  X-Robots-Tag: noindex\n  Content-Security-Policy: connect-src \'self\'; form-action \'self\'\n');

console.log('Public preview built:', assets.length, 'tracked static files.');
