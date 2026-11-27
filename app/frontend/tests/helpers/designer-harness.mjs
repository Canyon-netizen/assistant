import vm from 'node:vm';
import {readFileSync} from 'node:fs';
import {Element,walk} from './workflow-dom.mjs';
export const proposal = {id:'real_a',title:'软件候选',content:'只有实际生成的内容，无实验验证'};
export const result = (fields={}) => ({status:'ok',state:'completed',run_id:'a'.repeat(32),prompt:'固定原请求',
  proposals:[proposal],note:'当前单模型，未进行实验验证',persistence:{saved:true},ratings:{},generation:{model_calls_attempted:1},...fields});
export const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
export async function harness(answer=async()=>({ok:true,data:result()})) {
  const doc = new Element('document');
  doc.innerHTML='<div id="messages"></div><div id="empty-state"></div><textarea id="input"></textarea><button id="btn-send"></button><button id="btn-mode-designer"></button><div id="designer-banner" class="hidden"><span class="db-hint">多模型</span></div><div class="composer-wrap"></div>';
  doc.getElementById=id=>walk(doc).find(n=>n.id===id)||null;
  doc.createElement=tag=>new Element(tag);
  let requests=[],toasts=[],chat=0;
  const window={Chat:{toast:(...args)=>toasts.push(args)},sendMessage:async()=>chat++};
  doc.getElementById('btn-send').onclick=window.sendMessage;
  const ctx=vm.createContext({window,document:doc,console,Date,URLSearchParams,location:{search:''},
    fetchWithTimeout:async(url,init={},budget)=>{const req={url,method:init.method||'GET',body:init.body?JSON.parse(init.body):null,budget};requests.push(req);return answer(req);}});
  vm.runInContext(readFileSync(process.env.DESIGNER_CLIENT_SOURCE||new URL('../../js/designer-client.js',import.meta.url),'utf8'),ctx);
  await doc.emit('DOMContentLoaded');
  return {doc,designer:window.Designer,requests,toasts,window,chat:()=>chat,messages:doc.getElementById('messages')};
}
