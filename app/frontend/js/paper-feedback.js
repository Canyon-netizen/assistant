/* 每个挂载点独立管理状态；写入确认前保留旧状态，重挂载取消旧请求。 */
(function () {
  'use strict';
  const mounts=new WeakMap();
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const REASONS={off_topic:'和我的方向无关',too_theoretical:'太偏理论',benchmark_only:'只是刷榜',seen_similar:'看过类似的',other:'其他'};
  const object=x=>x&&typeof x==='object'&&!Array.isArray(x);
  function mount(host,{paperId,projects=[],onChange}={}) {
    mounts.get(host)?.dispose();
    host.classList.add('pf-host');
    projects=Array.isArray(projects)?projects.filter(p=>p&&typeof p.id==='string'&&typeof p.title==='string'):[];
    const s={state:{},busy:false,message:'',menu:'',serial:0,controller:null};
    const live=()=>mounts.get(host)===s;
    function button(action,label,attrs='') {
      return '<button type="button" data-pf-action="'+action+'"'+(s.busy?' disabled':'')+' '+attrs+'>'+esc(label)+'</button>';
    }
    function toggle(key,off,on) {
      return button(key,s.state[key]?on:off,'aria-pressed="'+!!s.state[key]+'"');
    }
    function menuButton(key,label) {
      return button(key,label,'aria-haspopup="menu" aria-expanded="'+(s.menu===key)+'"');
    }
    function paint() {
      const uninterested=!!(s.state.not_interested||s.state.not_interested_reason);
      host.innerHTML='<div class="pf-controls" aria-busy="'+s.busy+'">'
        +toggle('saved','收藏','已收藏')+toggle('meeting','加入组会候选','已加入组会候选')
        +(projects.length?menuButton('projects','加入课题'):'<button type="button" disabled>还没有课题</button>')
        +toggle('read','标已读','已读')+menuButton('reasons',uninterested?'更改不感兴趣原因':'不感兴趣')
        +(uninterested?button('cancel','取消'):'')+'</div>'
        +(s.menu?'<div class="pf-menu" role="menu" aria-label="'+(s.menu==='projects'?'选择课题':'不感兴趣原因')+'">'
          +(s.menu==='projects'?projects.map((p,i)=>button('project',p.title,'role="menuitem" data-pf-value="'+i+'"')).join('')
            :Object.entries(REASONS).map(([key,label])=>button('reason',label,'role="menuitem" data-pf-value="'+key+'"')).join(''))+'</div>':'')
        +(uninterested?'<p class="pf-hint">已记下：'+esc(Object.hasOwn(REASONS,s.state.not_interested_reason)?REASONS[s.state.not_interested_reason]:s.state.not_interested_reason||'不感兴趣')+'</p>':'')
        +(Array.isArray(s.state.projects)&&s.state.projects.length?'<p class="pf-hint">已加入课题：'+s.state.projects.map(id=>esc(projects.find(p=>p.id===id)?.title||id)).join('、')+'</p>':'')
        +'<p class="pf-message" role="status">'+esc(s.message)+'</p>';
    }
    async function request(body) {
      s.controller?.abort();
      const token=++s.serial,controller=new AbortController();s.controller=controller;
      const timer=setTimeout(()=>controller.abort(),8000);let changed=false;
      try {
        const response=await fetch('/api/paper-feedback'+(body?'':'?ids='+encodeURIComponent(paperId)),{
          method:body?'POST':'GET',signal:controller.signal,
          ...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})
        });
        const data=await response.json();
        if(!response.ok||data?.status!=='ok') {
          const error=Error(typeof data?.detail==='string'?data.detail:data?.error||'服务没有确认操作');
          error.status=response.status;throw error;
        }
        const next=body?data.user_state:data.feedback?.[paperId];
        if(!object(next))throw Error('服务没有返回可判读的反馈状态');
        if(!live()||token!==s.serial)return;
        s.state=next;s.message='';s.busy=false;paint();
        changed=!!body;
      } catch(error) {
        if(!live()||token!==s.serial)return;
        const reason=error.name==='AbortError'?'等待超过 8 秒':error.message;
        s.message=body?(error.status===409?reason:'没保存：'+reason):'状态未读取：'+reason;
        s.busy=false;paint();
      } finally {clearTimeout(timer);}
      // 回调异常不是保存失败，不能把已确认状态重新标成“没保存”。
      if(changed&&typeof onChange==='function')onChange(s.state);
    }
    function focus(action) {
      Array.from(host.querySelectorAll('[data-pf-action]')).find(n=>n.dataset.pfAction===action)?.focus();
    }
    async function click(event) {
      const target=event.target.closest('[data-pf-action]');
      if(!target||!live()||s.busy)return;
      const action=target.dataset.pfAction;
      if(action==='projects'||action==='reasons') {
        s.menu=s.menu===action?'':action;paint();
        if(s.menu)host.querySelector('.pf-menu')?.querySelector('button')?.focus();else focus(action);
        return;
      }
      const body={paper_id:paperId};
      if(['saved','meeting','read'].includes(action))Object.assign(body,{state:action,on:!s.state[action]});
      else if(action==='cancel')Object.assign(body,{state:'not_interested',on:false});
      else if(action==='reason'&&Object.hasOwn(REASONS,target.dataset.pfValue))Object.assign(body,{state:'not_interested',on:true,reason:target.dataset.pfValue});
      else if(action==='project'&&projects[Number(target.dataset.pfValue)])Object.assign(body,{state:'project',on:true,project_id:projects[Number(target.dataset.pfValue)].id});
      else return;
      s.menu='';s.busy=true;s.message='';paint();
      await request(body);
      if(live())focus(action==='reason'||action==='cancel'?'reasons':action==='project'?'projects':action);
    }
    function keydown(event) {
      if(event.key==='Escape'&&s.menu){const menu=s.menu;s.menu='';paint();focus(menu);event.preventDefault();}
    }
    s.dispose=()=>{++s.serial;s.controller?.abort();host.removeEventListener('click',click);host.removeEventListener('keydown',keydown);};
    mounts.set(host,s);host.addEventListener('click',click);host.addEventListener('keydown',keydown);paint();
    return request();
  }
  window.PaperFeedback={mount};
})();
