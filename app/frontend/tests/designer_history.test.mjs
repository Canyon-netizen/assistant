import test from 'node:test';
import assert from 'node:assert/strict';
import {harness,result,proposal,deferred} from './helpers/designer-harness.mjs';

test('模式按实际单模型标记；按钮与 Enter 均进设计接口，退出回聊天',async()=>{
  const h=await harness();h.designer.setMode(true);
  assert.match(h.doc.querySelector('.db-hint').textContent,/单模型/);
  assert.doesNotMatch(h.doc.getElementById('btn-mode-designer').title,/多 LLM|CoT/);
  h.doc.getElementById('input').value='实际按钮请求';await h.doc.getElementById('btn-send').onclick();
  h.doc.getElementById('input').value='实际 Enter 请求';await h.window.sendMessage();
  assert.deepEqual(h.requests.map(r=>r.body.prompt),['实际按钮请求','实际 Enter 请求']);assert.equal(h.chat(),0);
  assert.doesNotMatch(h.messages.textContent,/50%|置信度|DesignerAgent|校准/);
  h.designer.setMode(false);h.doc.getElementById('input').value='普通聊天';await h.doc.getElementById('btn-send').onclick();assert.equal(h.chat(),1);
});

test('模型不可用不渲染模板卡；忙碌时保留输入不重复发送',async()=>{
  const pending=deferred();const h=await harness(()=>pending.promise);h.designer.setMode(true);
  const running=h.designer.run('首次');h.doc.getElementById('input').value='待发送';await h.window.sendMessage();
  assert.equal(h.requests.length,1);assert.equal(h.doc.getElementById('input').value,'待发送');
  pending.resolve({ok:true,data:{status:'degraded',error:'模型不可用，可查看已保存方案',proposals:[]}});await running;
  assert.equal(h.messages.querySelectorAll('.design-card').length,0);assert.match(h.messages.textContent,/模型不可用/);assert.equal(h.designer.busy,false);
});

test('旧卡片评分绑定其 run；保存确认之前不显示已保存，失败恢复原评分',async()=>{
  const pending=deferred();let fail=false;
  const h=await harness(async req=>req.method==='POST'?fail?{ok:false,error:'网络断开'}:pending.promise:{ok:true,data:result()});
  h.designer._renderProposals(result({ratings:{real_a:{rating:2}}}));
  const card=h.messages.querySelector('.design-card'),select=card.querySelector('.dc-rating'),status=card.querySelector('.dc-rating-status');
  h.designer.lastPrompt='后来的另一请求';select.value='5';const saving=select.emit('change');
  assert.equal(status.textContent,'保存中…');assert.equal(select.disabled,true);
  assert.deepEqual(h.requests[0].body,{run_id:'a'.repeat(32),proposal_id:proposal.id,rating:5,comment:''});
  pending.resolve({ok:true,data:{status:'ok',run_id:'a'.repeat(32),proposal_id:proposal.id,rating:5,persistence:{saved:true}}});await saving;
  assert.equal(status.textContent,'已保存');assert.equal(select.value,'5');
  fail=true;select.value='3';await select.emit('change');assert.equal(select.value,'5');assert.equal(status.textContent,'未确认保存');
});

test('反馈超时或伪确认不冒充落盘，未保存候选不能评分',async()=>{
  for(const reply of [{ok:false,timedOut:true},{ok:true,data:{status:'ok',rating:4}},{ok:true,data:{status:'ok',run_id:'b'.repeat(32),proposal_id:proposal.id,rating:4,persistence:{saved:true}}}]){
    const h=await harness(async()=>reply);h.designer._renderProposals(result());const s=h.messages.querySelector('.dc-rating');s.value='4';await s.emit('change');
    assert.equal(s.value,'0');assert.match(h.messages.textContent,/未确认保存/);assert.ok(h.toasts.every(x=>!x[0].includes('评分已保存')));
  }
  const h=await harness();h.designer._renderProposals(result({run_id:null,persistence:{saved:false}}));const s=h.messages.querySelector('.dc-rating');
  assert.equal(s.disabled,true);s.value='5';await s.emit('change');assert.equal(h.requests.length,0);
});

test('生成超时明确未取消并指向历史，清除 spinner 与忙碌态',async()=>{
  const h=await harness(async()=>({ok:false,timedOut:true}));await h.designer.run('软件请求');
  assert.match(h.messages.textContent,/没有被取消.*后端可能仍在生成.*设计历史/s);assert.doesNotMatch(h.messages.textContent,/生成失败/);
  assert.equal(h.messages.querySelectorAll('.designer-loading').length,0);assert.equal(h.designer.busy,false);assert.equal(h.requests[0].budget,180000);
});

test('历史与分页只 GET；重新打开恢复实际内容和原评分；中断不重跑',async()=>{
  const h=await harness(async req=>({ok:true,data:req.url.includes('/history')?{status:'ok',runs:[{run_id:'a'.repeat(32),prompt:'原请求',state:'completed',created_at:1}],next_cursor:req.url.includes('?')?null:'a'.repeat(32)}:result({ratings:{real_a:{rating:4}}})}));
  await h.doc.querySelector('#designer-banner').querySelector('button').emit('click');
  assert.match(h.messages.textContent,/查看不会重新生成/);const buttons=h.messages.querySelectorAll('button');await buttons[0].emit('click');
  assert.equal(h.messages.querySelector('.dc-rating').value,'4');assert.match(h.messages.textContent,/只有实际生成/);
  await buttons[1].emit('click');assert.ok(h.requests.some(r=>r.url.includes('?before=')));assert.ok(h.requests.every(r=>r.method==='GET'));
  const stopped=await harness(async()=>({ok:true,data:{status:'interrupted',state:'interrupted',error:'应用已重启，未自动重跑'}}));await stopped.designer.openRun('a'.repeat(32));assert.match(stopped.messages.textContent,/未自动重跑/);assert.equal(stopped.requests.length,1);
});
