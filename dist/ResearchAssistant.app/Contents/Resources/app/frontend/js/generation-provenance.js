/* 本条回答的请求模型与供应商报告；不从当前设置反推历史。 */
(() => {
  'use strict';
  const STATES={running:'调用中',complete:'调用完成',failed:'调用失败',stopped:'调用停止',truncated:'达到输出上限'};
  const name=value=>typeof value==='string'&&value.trim()?value.trim():'未知';
  function mount(host,trace) {
    if(!host)return;
    const old=host.querySelector('.generation-provenance');if(old)old.remove();
    const block=document.createElement('details');block.className='generation-provenance';
    const summary=document.createElement('summary');block.appendChild(summary);
    const attempts=trace&&trace.version===1&&Array.isArray(trace.attempts)?trace.attempts:[];
    if(!attempts.length) {
      summary.textContent=trace&&trace.version===1?'模型尚未调用':'模型身份未留档';
      const p=document.createElement('p');p.textContent='本条没有可用的调用记录，无法用当前设置补齐模型身份。';block.appendChild(p);
    } else {
      const last=attempts[attempts.length-1]||{};
      summary.textContent='本条请求模型：'+name(last.provider)+' · '+name(last.requested_model);
      attempts.forEach((a,index)=>{
        a=a||{};
        const p=document.createElement('p');
        const reports=Array.isArray(a.reported_models)?a.reported_models.filter(v=>typeof v==='string'):[];
        p.textContent=(attempts.length>1?'调用 '+(index+1)+' · ':'')+(STATES[a.status]||'状态未知')+'；请求：'+name(a.provider)+' · '+name(a.requested_model)+'；服务商报告：'+(reports.length?reports.join(' / '):'未获得可用值')+(reports.length>1?'（报告值不一致，无法归属单个模型）':'');
        block.appendChild(p);
      });
      if(trace.requested_controls!==undefined){
        const controls=trace.requested_controls;
        const ok=Array.isArray(controls)&&controls.length<=attempts.length&&controls.every(c=>c&&Number.isInteger(c.attempt)&&c.attempt>=0&&c.attempt<attempts.length&&attempts[c.attempt].provider==='llama_cpp'&&Number.isInteger(c.reasoning_budget_tokens)&&c.reasoning_budget_tokens>=0&&c.reasoning_budget_tokens<=32767&&Number.isInteger(c.max_tokens)&&c.max_tokens>c.reasoning_budget_tokens&&c.execution_verified===false)&&new Set(controls.map(c=>c.attempt)).size===controls.length;
        if(!ok){const p=document.createElement('p');p.textContent='思考预算留档无法判读，执行状态未知。';block.appendChild(p);}
        else controls.forEach(c=>{const p=document.createElement('p');p.textContent=`已请求思考块预算 ${c.reasoning_budget_tokens} token；本次总输出上限 ${c.max_tokens} token。未核实服务执行，不能由思考字符数推算token。`;block.appendChild(p);});
      }
      const note=document.createElement('p');note.textContent='请求别名和服务商报告值分别留档；这些名称不验证模型权重。';block.appendChild(note);
    }
    host.appendChild(block);return block;
  }
  window.GenerationProvenance={mount};
})();
