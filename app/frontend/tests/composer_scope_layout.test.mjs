// 验证真实入口 HTML 的输入容器结构；尺寸与取消交互另由浏览器核验。
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {Element} from './helpers/workflow-dom.mjs';

const html=readFileSync(new URL('../index.html',import.meta.url),'utf8');
test('论文范围条独立于底部横排，保留输入、发送和两层取消入口',()=>{
  const start=html.indexOf('<div id="composer"'),end=html.indexOf('</main>',start);
  assert.ok(start>0 && end>start);
  const root=new Element('div');root.innerHTML=html.slice(start,end).replace(/<!--[\s\S]*?-->/g,'');
  const wrap=root.querySelector('.composer-wrap'),footer=root.querySelector('.composer-footer');
  const scope=root.querySelector('#paper-scope-bar');
  assert.ok(wrap && footer && scope);
  assert.equal(scope.parentElement,wrap,'范围条进入 footer 会挤压快捷提示和发送按钮');
  assert.equal(footer.parentElement,wrap);
  assert.equal(root.querySelector('#input').parentElement,wrap);
  assert.equal(root.querySelector('#btn-send').parentElement.parentElement,footer);
  assert.equal(root.querySelector('#paper-scope-section-clear').parentElement,scope);
  assert.equal(scope.querySelectorAll('.paper-scope-clear').length,2);
  assert.ok(wrap.children.indexOf(scope)>wrap.children.indexOf(footer));
});
