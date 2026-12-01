import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const frontend = new URL('../', import.meta.url);
const vendor = new URL('vendor/', frontend);

function assetReferences(html) {
  const tags = /<!--[\s\S]*?-->|<(script|link)\b((?:"[^"]*"|'[^']*'|[^'">])*)>/gi;
  const attributes = /([^\s=/'"<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?/g;
  const references = [];

  for (const [, tag, source] of html.matchAll(tags)) {
    if (!tag) continue;
    const urlAttribute = tag.toLowerCase() === 'script' ? 'src' : 'href';
    for (const [, name, doubleQuoted, singleQuoted, unquoted] of source.matchAll(attributes)) {
      if (name.toLowerCase() === urlAttribute) {
        references.push((doubleQuoted ?? singleQuoted ?? unquoted ?? '').trim());
      }
    }
  }
  return references;
}

function vendorScript(path) {
  return new vm.Script(readFileSync(new URL(path, vendor), 'utf8'), { filename: path });
}

test('前端 HTML 的脚本和链接资源均不依赖外部 HTTP URL', () => {
  for (const directory of [frontend, new URL('components/', frontend)]) {
    for (const name of readdirSync(directory)) {
      if (!name.endsWith('.html')) continue;
      const file = new URL(name, directory);
      for (const reference of assetReferences(readFileSync(file, 'utf8'))) {
        assert.doesNotMatch(reference, /^https?:\/\//i, file.pathname + ' 引用了 ' + reference);
      }
    }
  }
});

test('首页引用的本地依赖文件均存在且非空', () => {
  const html = readFileSync(new URL('index.html', frontend), 'utf8');
  const references = assetReferences(html).filter(url => url.startsWith('/static/vendor/'));
  assert.ok(references.length >= 5, '首页应引用两份依赖样式和三份依赖脚本');
  for (const reference of references) {
    const file = new URL(reference.slice('/static/'.length), frontend);
    const stat = statSync(file);
    assert.ok(stat.isFile() && stat.size > 0, reference + ' 应指向非空文件');
  }
});

test('KaTeX 样式引用的每个字体文件都在本地', () => {
  const css = new URL('katex/katex.min.css', vendor);
  const fonts = [...readFileSync(css, 'utf8').matchAll(/url\(\s*(["']?)(fonts\/[^"'()\s]+)\1\s*\)/gi)];
  assert.ok(fonts.length > 0, 'KaTeX 样式应包含字体 URL');
  for (const [, , path] of fonts) {
    assert.ok(statSync(new URL(path, css)).isFile(), path + ' 应指向字体文件');
  }
});

test('离线 highlight.js 能高亮 Python 关键字', () => {
  const sandbox = {};
  vendorScript('highlight/highlight.min.js').runInNewContext(sandbox);
  const result = sandbox.hljs.highlight('def f(x): return x + 1', { language: 'python' });
  assert.match(result.value, /hljs-keyword/);
});

test('离线 KaTeX 能渲染积分公式', () => {
  const sandbox = {};
  vendorScript('katex/katex.min.js').runInNewContext(sandbox);
  const html = sandbox.katex.renderToString(String.raw`\int_0^\infty e^{-x^2}\,dx = \frac{\sqrt{\pi}}{2}`);
  assert.match(html, /<span class="katex"/);
});

test('Mermaid UMD 可编译并注册模块工厂', () => {
  const path = 'mermaid/mermaid.min.js';
  const source = readFileSync(new URL(path, vendor), 'utf8');
  const bundle = new vm.Script(source, { filename: path });
  assert.match(source, /module\.exports=\w+\(\)/);
  assert.match(source, /\.mermaid=\w+\(\)/);

  // AMD 分支注册工厂，浏览器 DOM 只在调用工厂时才需要。
  const factories = [];
  const define = factory => factories.push(factory);
  define.amd = true;
  bundle.runInNewContext({ define });
  assert.equal(factories.length, 1);
  assert.equal(typeof factories[0], 'function');
});
