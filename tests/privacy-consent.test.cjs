const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const assert = require('node:assert/strict');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '..', 'privacy-consent.js'), 'utf8');

function renderConsent(lang, pageUrl) {
  function element(tag) {
    return {
      tag,
      children: [],
      append(...children) { this.children.push(...children); },
      appendChild(child) { this.children.push(child); },
      setAttribute() {},
      addEventListener() {},
      set href(value) { this._href = new URL(value, pageUrl).href; },
      get href() { return this._href; }
    };
  }
  const document = {
    documentElement: { lang },
    readyState: 'complete',
    body: element('body'),
    head: element('head'),
    createElement: element
  };
  const window = {};
  vm.runInNewContext(source, {
    document,
    window,
    localStorage: { getItem() { return null; } }
  });
  const panel = document.body.children.find(e => e.tag === 'section');
  return panel.children.find(e => e.tag === 'a');
}

const site = 'https://comextoolbox.com';
for (const [lang, policy, label, pagePaths] of [
  ['es', '/privacidad.html', 'Política de privacidad', ['/', '/index.html', '/tools/access2markets.html', '/blog/articulos/ejemplo.html']],
  ['en', '/privacy.html', 'Privacy policy', ['/index-en.html', '/tools/access2markets-en.html', '/blog/articles/example.html']]
]) {
  for (const pagePath of pagePaths) {
    test(`${lang}: privacy link from ${pagePath}`, () => {
      const link = renderConsent(lang, site + pagePath);
      assert.equal(link.href, site + policy);
      assert.equal(link.textContent, label);
    });
  }
}
