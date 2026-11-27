// 工作流生产入口共用的 DOM 装置，模拟销毁与移动；布局由浏览器核验。
import assert from 'node:assert/strict';
const decode = s => s.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');
const walk = node => node.children.flatMap(n => [n,...walk(n)]);
const matches = (node, selector) => {
  const name = selector.match(/\[data-name="([^"]+)"\]/)?.[1];
  if (name != null && node.dataset.name !== name) return false;
  const cls = selector.match(/^\.([\w-]+)/)?.[1];
  if (cls) return node.className.split(' ').includes(cls);
  const attr = selector.match(/^\[data-([\w-]+)\]/)?.[1];
  if (attr) return attr.replace(/-([a-z])/g,(_,c)=>c.toUpperCase()) in node.dataset;
  return selector[0] === '#' ? node.id === selector.slice(1) : node.tag === selector;
};
class Element {
  constructor(tag='div') {
    this.tag=tag; this.children=[]; this.dataset={}; this.style={}; this.events={};
    this.className=''; this.id=''; this.hidden=false; this.disabled=false; this.checked=false; this.value=''; this._text='';
    this.classList={add:c=>{if(!this.className.split(' ').includes(c))this.className+=' '+c;},
      remove:c=>{this.className=this.className.split(' ').filter(v=>v!==c).join(' ');},
      toggle:c=>this.className.split(' ').includes(c)?this.classList.remove(c):this.classList.add(c)};
  }
  set innerHTML(html) {
    for(const child of this.children)child.parentNode=null;
    this.children=[]; this._text='';
    const stack=[this];
    for(const token of html.match(/<[^>]+>|[^<]+/g)||[]) {
      if(token.startsWith('</')) { if(stack.length>1)stack.pop(); continue; }
      if(!token.startsWith('<')) { stack.at(-1)._text+=decode(token); continue; }
      const tag=token.match(/^<([\w-]+)/)?.[1]; if(!tag)continue;
      const n=new Element(tag);
      for(const m of token.matchAll(/([\w-]+)="([^"]*)"/g))n.setAttribute(m[1],decode(m[2]));
      n.hidden=/\shidden(?:\s|>)/.test(token); n.selected=/\sselected(?:\s|>)/.test(token);
      const attributes=token.replace(/="[^"]*"/g,'=""');
      // HTML 允许无值 data 属性；委托点击须与浏览器的 dataset 一致。
      for(const m of attributes.matchAll(/\s(data-[\w-]+)(?=\s|\/?>)/g))n.setAttribute(m[1],'');
      n.disabled=/\sdisabled(?:\s|>)/.test(attributes); n.checked=/\schecked(?:\s|>)/.test(attributes);
      n.readOnly=/\sreadonly(?:\s|>)/.test(attributes); n.open=/\sopen(?:\s|>)/.test(attributes);
      stack.at(-1).appendChild(n);
      if(!['input','br','hr'].includes(tag))stack.push(n);
    }
    for(const n of walk(this)) {
      if(n.tag==='textarea')n.value=n.textContent;
      if(n.tag==='select')n.value=(n.children.find(o=>o.selected)||n.children[0])?.value||'';
    }
  }
  get innerHTML() { return this.textContent; }
  set textContent(text) { for(const n of this.children)n.parentNode=null; this.children=[]; this._text=text; }
  get textContent() { return this._text+this.children.map(n=>n.textContent).join(''); }
  get parentElement() { return this.parentNode; }
  setAttribute(key,value) {
    if(key==='class')this.className=value;
    else if(key==='style')for(const part of value.split(';')){const [k,v]=part.split(':');if(k)this.style[k.trim()]=v?.trim();}
    else if(key.startsWith('data-'))this.dataset[key.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=value;
    else this[key]=value;
  }
  appendChild(n) { n.remove(); n.parentNode=this; this.children.push(n); return n; }
  remove() { if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(n=>n!==this); this.parentNode=null; }
  replaceWith(n) {
    const parent=this.parentNode,index=parent.children.indexOf(this); n.remove();
    parent.children[index]=n; n.parentNode=parent; this.parentNode=null;
  }
  insertAdjacentHTML(position,html) { assert.equal(position,'beforeend'); const box=new Element(); box.innerHTML=html; for(const n of [...box.children])this.appendChild(n); }
  querySelectorAll(selector) { return walk(this).filter(n=>selector.split(',').some(part=>matches(n,part.trim()))); }
  querySelector(selector) { return this.querySelectorAll(selector)[0]||null; }
  closest(selector) { for(let n=this;n;n=n.parentNode)if(matches(n,selector))return n; return null; }
  addEventListener(type,fn) { (this.events[type]||=[]).push(fn); }
  removeEventListener(type,fn) { this.events[type]=(this.events[type]||[]).filter(f=>f!==fn); }
  getBoundingClientRect() { return this.rect || {left:0,top:0,width:900,height:370}; }
  setPointerCapture() {}
  scrollIntoView() {}
  async emit(type, extras={}) {
    if(type==='click' && this.disabled)return;
    let stopped=false; const ev={target:this,button:0,preventDefault(){},stopPropagation(){stopped=true;},...extras};
    for(let n=this;n&&!stopped;n=n.parentNode)for(const fn of n.events[type]||[])await fn(ev);
  }
}

export { Element, walk };
