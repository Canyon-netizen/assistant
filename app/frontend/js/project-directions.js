/* 方向只起草，人工确认后生效；生成轮询属于本次挂载，离开即销毁。 */
(function () {
  'use strict';
  const SOURCES={user:'手动',ai:'助手起草',migrated:'从旧订阅迁入'};
  const STATES={active:'生效',superseded:'被取代',draft:'草稿',generating:'起草中',failed:'失败',cancelled:'已取消'};
  const stores=new Map();let current=null;
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const size=s=>Array.from(s).length;
  const url=pid=>'/api/research-projects/'+pid+'/directions';
  const blank=()=>({tag:'',description:'',categories:'',lanes:[''],exclude:''});
  const fresh=()=>({data:null,working:null,editor:null,baseline:'',editingVersion:null,editRevision:null,ai:false,text:'',lastTurn:null,materials:new Set(),papers:[],paperMessage:'',message:'',busy:false,ready:false,confirm:false,history:false,historyItem:null,historyMessage:'',create:null});
  const state=pid=>{if(!stores.has(pid))stores.set(pid,fresh());return stores.get(pid);};
  const live=c=>current===c&&!c.disposed&&document.getElementById(c.host.id||'rp-directions')===c.host;
  function time(value){if(!value)return '未确认';const d=new Date(typeof value==='number'?value*1000:value);return Number.isNaN(d.getTime())?'时间不可读':d.toLocaleString();}
  function bodyOK(body){return body&&Array.isArray(body.directions)&&body.directions.every(d=>d&&typeof d.tag==='string'&&typeof d.description==='string'
    &&Array.isArray(d.categories)&&d.categories.every(x=>typeof x==='string')&&Array.isArray(d.exclude)&&d.exclude.every(x=>typeof x==='string')
    &&Array.isArray(d.lanes)&&d.lanes.every(l=>l&&typeof l.query_en==='string'&&typeof l.requirement==='string'))&&typeof body.note==='string';}
  function versionOK(v,pid,n){return v&&v.project_id===pid&&Number.isSafeInteger(v.version)&&v.version>0&&(!n||v.version===n)&&Object.hasOwn(STATES,v.status)&&Object.hasOwn(SOURCES,v.source)
    &&(!['active','draft','superseded'].includes(v.status)||bodyOK(v.body));}
  async function request(endpoint,method='GET',body,c){
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),8000);
    const job={controller,timeout};c?.requests.add(job);
    try{
      const r=await fetch(endpoint,{method,signal:controller.signal,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await r.json();
      if(!r.ok||!['ok','generating'].includes(data.status)){const error=Error(typeof data.detail==='string'?data.detail:data.reason||'服务没有确认操作');error.status=r.status;throw error;}
      return data;
    }finally{clearTimeout(timeout);c?.requests.delete(job);}
  }
  function button(action,label,disabled=false,extra=''){return `<button type="button" data-pd-action="${action}"${extra}${disabled?' disabled':''}>${label}</button>`;}
  function bodyHTML(body){
    if(!body?.directions)return '';
    return body.directions.map(d=>`<article class="pd-direction"><h5><span class="pd-tag">${esc(d.tag)}</span></h5><p>${esc(d.description)}</p>
      <dl><dt>分类</dt><dd>${esc(d.categories?.join('、')||'未指定')}</dd><dt>检索式</dt><dd>${(d.lanes||[]).map(l=>`<div class="pd-query"><code>${esc(l.query_en)}</code>${l.requirement?`<p>${esc(l.requirement)}</p>`:''}</div>`).join('')}</dd><dt>不想看</dt><dd>${esc(d.exclude?.join('、')||'无')}</dd></dl></article>`).join('')+(body.note?`<p class="pd-note">${esc(body.note)}</p>`:'');
  }
  function editorFrom(body){return {directions:body?.directions?.map(d=>({tag:d.tag,description:d.description,categories:d.categories.join(', '),lanes:d.lanes.map(l=>l.query_en+(l.requirement?' | '+l.requirement:'')),exclude:d.exclude.join(', ')}))||[blank()],note:body?.note||''};}
  function field(name,value,n,label,limit,disabled){return `<label>${label}<textarea data-pd-field="${name}" data-direction="${n}" rows="${name==='description'?2:1}"${limit?` maxlength="${limit}"`:''}${disabled?' disabled':''}>${esc(value)}</textarea></label>`;}
  function editorHTML(s){
    return `<form id="pd-editor" novalidate>${s.editor.directions.map((d,n)=>`<fieldset><legend>方向 ${n+1}</legend>
      ${field('tag',d.tag,n,'方向 tag（1–40 字，不含 /）',40,s.busy)}${field('description',d.description,n,'方向描述（必填）',300,s.busy)}${field('categories',d.categories,n,'分类（逗号分隔）',null,s.busy)}
      <p>检索式每行一条：query_en，可选在「 | 」后填写 requirement。</p>
      ${d.lanes.map((lane,j)=>`<div class="pd-lane"><label>检索式 ${j+1}<textarea rows="1" data-pd-field="lane" data-direction="${n}" data-lane="${j}"${s.busy?' disabled':''}>${esc(lane)}</textarea></label>${button('remove-lane','删除检索式',s.busy||d.lanes.length===1,` data-direction="${n}" data-lane="${j}"`)}</div>`).join('')}
      ${button('add-lane','＋ 添加检索式',s.busy||d.lanes.length>=6,` data-direction="${n}"`)}${field('exclude',d.exclude,n,'不想看（逗号分隔）',null,s.busy)}
      ${button('remove-direction','删除方向',s.busy||s.editor.directions.length===1,` data-direction="${n}"`)}</fieldset>`).join('')}
      ${button('add-direction','＋ 添加方向',s.busy||s.editor.directions.length>=8)}${field('note',s.editor.note,0,'备注',500,s.busy)}
      <p id="pd-unsaved">${JSON.stringify(s.editor)!==s.baseline?'有未保存修改，请先保存草稿再确认。':'正在编辑；保存或取消编辑后再确认。'}</p><div class="pro-actions"><button type="submit"${s.busy?' disabled':''}>保存草稿</button>${button('close-editor','取消编辑',s.busy)}</div><p id="pd-edit-error" role="alert">${esc(s.editError||'')}</p></form>`;
  }
  function diffHTML(active,draft){
    const before=active?.body?.directions||[],after=draft.body.directions;
    const added=after.filter(d=>!before.some(x=>x.tag===d.tag)).map(d=>d.tag),removed=before.filter(d=>!after.some(x=>x.tag===d.tag)).map(d=>d.tag);
    const count=ds=>ds.reduce((n,d)=>n+d.lanes.length,0);
    return `<p>新增方向：${esc(added.join('、')||'无')}</p><p>删除方向：${esc(removed.join('、')||'无')}</p><p>检索式总数：${count(before)} → ${count(after)}</p>`
      +after.map(d=>{const n=before.find(x=>x.tag===d.tag)?.lanes.length||0;return `<p>${esc(d.tag)}：检索式 ${n} → ${d.lanes.length}</p>`;}).join('');
  }
  function paint(c){
    if(!live(c))return;const s=c.s,archived=c.project.status==='archived',d=s.working,blocked=s.busy||!s.ready;
    const conversation=c.conversation;
    c.host.classList.add('pd-host');
    let html=conversation?'<p class="pro-desc">告诉助手希望收录什么。确认草稿后，此工作区的扫描和推荐会按新方向运行。</p>':'<h3>关注方向</h3><p class="pro-desc">关注方向决定每天扫描和推荐看什么。助手只起草，<strong>你确认之后才生效</strong>；每次修改都会留下版本。</p>';
    html+=`<p id="pd-message" role="status">${esc(s.message)}</p>${archived?'<p>课题已归档，关注方向只读；恢复课题后才能修改。</p>':''}`;
    if(!conversation||(!s.ready&&!s.busy&&s.message))html+=`<div class="pro-actions">${button('refresh','重新读取方向',s.busy)}</div>`;
    const active=s.data?.active;
    const activeContent=active?`<p class="pro-desc">${esc(SOURCES[active.source])} · 确认时间：${esc(time(active.confirmed_at))}</p>${bodyHTML(active.body)}`:s.ready?'<p>还没有已确认的方向。</p>':'<p>生效方向尚未读取。</p>';
    html+=conversation?`<details class="pd-card"><summary>已生效的关注内容${active?' · v'+active.version:''}</summary>${activeContent}</details>`:
      `<section class="pd-card"><h4>当前生效版本${active?' v'+active.version:''}</h4>${activeContent}</section>`;
    if(conversation&&s.lastTurn&&s.lastTurn.version===(d||active)?.version)html+=`<p class="kb-focus-question"><strong>你</strong> ${esc(s.lastTurn.text)}</p>`;
    if(d){
      html+=`<section class="pd-card"><h4>${conversation&&d.source==='ai'?'助手 · ':''}${d.status==='draft'?'草稿 v'+d.version+'（'+esc(SOURCES[d.source])+'）':esc(STATES[d.status])+' v'+d.version}</h4>`;
      if(d.status==='generating')html+='<p>助手正在起草…</p>';
      if(d.reason)html+=`<p>${esc(d.reason)}</p>`;
      if(d.status==='draft'){
        if(d.origin?.rationale)html+=`<aside class="pd-rationale"><h5>助手的依据和不确定的地方</h5><p>这是助手的说明，不是事实</p><p>${esc(d.origin.rationale)}</p></aside>`;
        if(!s.editor)html+=bodyHTML(d.body);
        if(!archived)html+=`<div class="pro-actions">${button('edit','编辑草稿',blocked||!!s.editor)}${button('confirm','确认生效',blocked||!!s.editor)}</div>`;
      }
      if(!archived&&['draft','generating'].includes(d.status))html+=button('cancel','取消',blocked);
      if(!archived&&d.status==='failed'){
        if(!conversation)html+=button('ai','重新起草',blocked);
        if(conversation&&s.data?.draft)html+=button('previous-draft','使用之前的草稿',blocked);
      }
      html+='</section>';
    }
    if(!archived){
      html+=`<div class="pro-actions">${conversation?'':button('ai','让助手起草',blocked||d?.status==='generating'||!!s.editor)}${button('manual','手动编写方向',blocked||['generating','draft'].includes(d?.status)||!!s.editor)}</div>`;
      if((conversation||s.ai)&&!s.editor)html+=`<form id="pd-ai-form" class="pd-card" novalidate><label for="pd-text">${conversation?(d?.status==='draft'||active?'告诉助手还要调整什么':'告诉助手你关心什么'):'写一段话：你在做什么、关心什么、不想看什么'}</label><textarea id="pd-text" rows="${conversation?3:4}" maxlength="3000" required${conversation?' placeholder="例如：关注视觉模型评估，优先看有公开代码的研究"':''}${s.busy?' disabled':''}>${esc(s.text)}</textarea><p id="pd-remaining" aria-live="polite">剩余 ${3000-size(s.text)} 字</p>
        <details${s.materials.size?' open':''}><summary>附上课题文献架里的论文作材料（可选，最多 10 篇）</summary><p>${esc(s.paperMessage)}</p>${s.papers.map((p,i)=>`<label class="pd-material"><input type="checkbox" data-pd-paper="${i}"${s.materials.has(p.paper_id)?' checked':''}${s.busy?' disabled':''}>${esc(p.title||p.title_at_add||p.paper_id)}</label>`).join('')}</details>
        <div class="pro-actions"><button type="submit"${blocked||d?.status==='generating'?' disabled':''}>${conversation?'发送':'开始起草'}</button>${conversation?'':button('close-ai','收起',s.busy)}</div></form>`;
      if(s.editor)html+=editorHTML(s);
      if(s.confirm&&d?.status==='draft'&&!s.editor)html+=`<div class="pd-confirm-overlay"><section class="pd-confirm pd-card" role="dialog" aria-modal="true" aria-labelledby="pd-confirm-title" tabindex="-1"><h4 id="pd-confirm-title">确认生效 v${d.version}</h4><p>确认后，每日扫描、推荐和入库会按这一版方向进行；旧版本保留。</p><h5>与当前生效版本的差异摘要</h5>${diffHTML(s.data.active,d)}<div class="pro-actions">${button('confirm-send','确认',blocked)}${button('confirm-close','返回',s.busy)}</div></section></div>`;
    }
    html+=`<details id="pd-history"${s.history?' open':''}><summary>版本历史</summary>${(s.data?.versions||[]).map(v=>`<div class="pd-history-row">${button('history',`v${v.version} · ${esc(STATES[v.status])} · ${esc(SOURCES[v.source])} · ${esc(time(v.confirmed_at||v.created_at))}`,false,` data-version="${v.version}"`)}</div>`).join('')||'<p>暂无版本记录。</p>'}${s.historyMessage?`<p role="status">${esc(s.historyMessage)}</p>`:''}${s.historyItem?`<article class="pd-card"><h4>版本 v${s.historyItem.version}（只读）</h4><p>${esc(STATES[s.historyItem.status])} · ${esc(SOURCES[s.historyItem.source])}</p>${bodyHTML(s.historyItem.body)}<p>${esc(s.historyItem.reason||'')}</p></article>`:''}</details>`;
    c.host.innerHTML=html;
  }
  function remember(){
    const c=current;if(!c||!live(c))return;const s=c.s;
    const text=c.host.querySelector('#pd-text');if(text)s.text=text.value;
    const history=c.host.querySelector('#pd-history');if(history)s.history=history.open;
    if(s.editor)for(const node of c.host.querySelectorAll('[data-pd-field]')){
      const d=s.editor.directions[Number(node.dataset.direction)],key=node.dataset.pdField;
      if(key==='note')s.editor.note=node.value;else if(d){if(key==='lane')d.lanes[Number(node.dataset.lane)]=node.value;else d[key]=node.value;}
    }
  }
  function stopPoll(c){clearTimeout(c.timer);c.timer=null;}
  function poll(c){stopPoll(c);if(live(c)&&c.s.working?.status==='generating')c.timer=setTimeout(()=>{c.timer=null;if(live(c))return load(c);dispose(c);},3000);}
  async function load(c){
    if(!live(c))return;remember();stopPoll(c);c.s.ready=false;const seq=++c.load;
    try{
      const data=await request(url(c.project.id),'GET',null,c);if(!live(c)||seq!==c.load)return;
      if(!Number.isSafeInteger(data.revision)||data.revision<1||!Array.isArray(data.versions)||data.versions.some(v=>!v||!Number.isSafeInteger(v.version)||v.version<1||!Object.hasOwn(STATES,v.status)||!Object.hasOwn(SOURCES,v.source))
          ||(data.active&&(!versionOK(data.active,c.project.id)||data.active.status!=='active'))||(data.draft&&(!versionOK(data.draft,c.project.id)||!['draft','generating','failed'].includes(data.draft.status))))throw Error('方向列表与课题身份或版本不一致');
      // list 的 draft 只含待确认草稿；生成中和失败版本须沿 versions 补读。
      const latest=data.versions.reduce((a,v)=>!a||v.version>a.version?v:a,null);let working=data.draft;
      if(latest&&['generating','failed'].includes(latest.status)&&(!working||latest.version>working.version)){
        working=(await request(url(c.project.id)+'/'+latest.version,'GET',null,c)).direction;
        if(!versionOK(working,c.project.id,latest.version))throw Error('起草版本与请求不一致');
      }
      if(!live(c)||seq!==c.load)return;
      if(working&&!versionOK(working,c.project.id))throw Error('草稿版本无法确认');
      c.s.data=data;c.s.working=working;c.s.ready=true;
      if(c.s.message.startsWith('方向读取失败：'))c.s.message='已读取关注方向。';
      if(c.s.editor&&c.s.editingVersion!==null&&working?.version!==c.s.editingVersion)c.s.message='草稿版本已变化；本地编辑保留，请取消编辑后核对最新版本。';
    }catch(error){if(!live(c)||seq!==c.load)return;c.s.ready=false;c.s.message='方向读取失败：'+error.message;}
    if(live(c)&&seq===c.load){paint(c);poll(c);}
  }
  async function readPapers(c){
    const seq=++c.paperLoad;c.s.paperMessage='正在读取文献架…';paint(c);
    try{
      const data=await request('/api/research-projects/'+c.project.id+'/papers','GET',null,c);if(!live(c)||seq!==c.paperLoad)return;
      const items=data.shelf?.items||data.items;
      if(!Array.isArray(items)||(data.shelf?.project_id&&data.shelf.project_id!==c.project.id))throw Error('文献清单无法判读');
      c.s.papers=items.filter(p=>p.state==='active'&&typeof p.paper_id==='string');
      c.s.materials=new Set([...c.s.materials].filter(id=>c.s.papers.some(p=>p.paper_id===id)));
      c.s.paperMessage=c.s.papers.length?'只列在架文献，可选最多 10 篇。':'文献架暂无在架论文，可直接起草。';
    }catch(error){if(!live(c)||seq!==c.paperLoad)return;c.s.papers=[];c.s.materials.clear();c.s.paperMessage='文献读取失败：'+error.message+'；仍可不带材料起草。';}
    if(live(c))paint(c);
  }
  const split=s=>[...new Set(s.split(/[,，]/).map(x=>x.trim()).filter(Boolean))];
  function validated(editor){
    const tags=new Set();if(editor.directions.length<1||editor.directions.length>8)throw Error('须包含 1 至 8 个方向');
    const directions=editor.directions.map((d,i)=>{
      const tag=d.tag.trim(),description=d.description.trim(),categories=split(d.categories),exclude=split(d.exclude),label='方向 '+(i+1);
      if(!tag||size(tag)>40||tag.includes('/')||tags.has(tag))throw Error(label+'：tag 须为 1 至 40 字，不含 /，且课题内须唯一');tags.add(tag);
      if(!description||size(description)>300)throw Error(label+'：描述须为 1 至 300 字');
      if(categories.length>10||categories.some(x=>! /^[A-Za-z][A-Za-z0-9.-]{0,39}$/.test(x)))throw Error(label+'：至多 10 个分类，分类格式不合法');
      if(exclude.length>20||exclude.some(x=>size(x)>60))throw Error(label+'：不想看须为至多 20 项，每项最多 60 字');
      const rows=d.lanes.flatMap(row=>row.split(/\r?\n/));
      if(rows.length<1||rows.length>6)throw Error(label+'：须包含 1 至 6 条检索式');
      const lanes=rows.map((row,j)=>{const at=row.indexOf(' | '),query_en=(at<0?row:row.slice(0,at)).trim(),requirement=at<0?'':row.slice(at+3).trim();
        if(!query_en||size(query_en)>300)throw Error(label+'：检索式须为 1 至 300 字');return {lane_id:tag+'/k'+(j+1),kind:'keyword',query_en,requirement};});
      return {tag,description,categories,lanes,exclude};
    });
    if(size(editor.note.trim())>500)throw Error('备注最多 500 字');return {directions,note:editor.note.trim()};
  }
  function openEditor(c,body,version){const s=c.s;s.editor=editorFrom(body);s.baseline=JSON.stringify(s.editor);s.editingVersion=version;s.editRevision=s.data.revision;s.editError='';s.ai=false;s.confirm=false;paint(c);}
  async function mutate(c,endpoint,method,body,kind){
    const s=c.s;if(s.busy||!s.ready||c.project.status==='archived')return;stopPoll(c);s.busy=true;s.confirm=false;s.message='正在确认保存…';paint(c);
    try{
      const data=await request(endpoint,method,body,c);if(!live(c))return;
      const expected=endpoint.startsWith(url(c.project.id)+'/draft')?null:Number(endpoint.slice(url(c.project.id).length+1).split('/')[0]);
      if(!versionOK(data.direction,c.project.id,expected)||!Number.isSafeInteger(data.direction.revision)||data.direction.revision<1
          ||(kind==='confirm'&&data.direction.status!=='active'))throw Error('服务没有确认本次方向的身份');
      // 先保留已确认的生成回执；随后列表暂时不可读时，仍须继续轮询这一版。
      s.working=['draft','generating','failed'].includes(data.direction.status)?data.direction:null;
      if(kind==='save'){s.editor=null;s.editError='';s.create=null;}
      if(kind==='cancel')s.editor=null;
      if(kind==='create'){
        s.create=null;s.ai=false;
        if(c.conversation){
          s.lastTurn={version:data.direction.version,text:body.text};s.text='';
          const input=c.host.querySelector('#pd-text');if(input)input.value='';
        }
      }
      if(kind==='confirm'){
        const previous=s.data.revision;
        // 已知的本窗口 revision 增量交给工作台同步目标草稿，避免确认方向后目标误冲突。
        c.project.revision=data.direction.revision;
        window.dispatchEvent?.(new CustomEvent('project-directions-confirmed',{detail:{project_id:c.project.id,previous_revision:previous,revision:data.direction.revision}}));
        if(c.conversation)void window.ProjectContext?.refresh?.();
      }
      s.message='confirm'===kind?'关注方向已确认生效。':'草稿操作已确认。';await load(c);
    }catch(error){
      if(!live(c))return;
      if(kind==='create'&&[404,409,422].includes(error.status))s.create=null;
      if(error.status===409){await load(c);if(!live(c))return;s.message='课题已被修改，请刷新后再确认';}
      else {s.message=error.message;if(kind==='save')s.editError=error.message;}
    }finally{if(live(c)){s.busy=false;paint(c);poll(c);}}
  }
  async function submitAI(c){
    remember();const s=c.s;
    if(!s.text.trim()||size(s.text)>3000){s.message='请填写 1 至 3000 字的非空文本';paint(c);return;}
    const materials=[...s.materials].filter(id=>s.papers.some(p=>p.paper_id===id&&p.state==='active'));
    if(materials.length>10){s.message='材料最多选择 10 篇';paint(c);return;}
    const content={mode:'ai',text:s.text,materials};
    if(c.conversation){
      const basis=s.working?.status==='draft'?s.working:s.data?.draft||s.data?.active;
      const retry=s.create?.content;
      if(retry?.text===content.text&&JSON.stringify(retry.materials)===JSON.stringify(materials)){
        if(retry.basis_version!==undefined)content.basis_version=retry.basis_version;
      }else if(basis)content.basis_version=basis.version;
    }
    if(!s.create||JSON.stringify(s.create.content)!==JSON.stringify(content))s.create={content,body:{...content,request_id:crypto.randomUUID().replaceAll('-','')}};
    return mutate(c,url(c.project.id)+'/draft','POST',s.create.body,'create');
  }
  async function save(c){
    remember();const s=c.s;if(!s.editor)return;
    let body;try{body=validated(s.editor);}catch(error){s.editError=error.message;paint(c);return;}
    if(s.editingVersion!==null)return mutate(c,url(c.project.id)+'/'+s.editingVersion,'PATCH',{body,revision:s.editRevision},'save');
    const content={mode:'manual',body};if(!s.create||JSON.stringify(s.create.content)!==JSON.stringify(content))s.create={content,body:{...content,request_id:crypto.randomUUID().replaceAll('-','')}};
    return mutate(c,url(c.project.id)+'/draft','POST',s.create.body,'save');
  }
  async function history(c,n){
    const s=c.s,seq=++c.historyLoad;s.history=true;s.historyItem=null;s.historyMessage='正在读取版本…';paint(c);
    try{const data=await request(url(c.project.id)+'/'+n,'GET',null,c);if(!live(c)||seq!==c.historyLoad)return;
      if(!versionOK(data.direction,c.project.id,n))throw Error('历史版本与请求不一致');s.historyItem=data.direction;s.historyMessage='';
    }catch(error){if(!live(c)||seq!==c.historyLoad)return;s.historyMessage=error.message;}
    paint(c);
  }
  async function action(c,event){
    const node=event.target.closest('[data-pd-action]');if(!node||!live(c))return;event.stopPropagation();remember();const s=c.s,a=node.dataset.pdAction;
    if(a==='history')return history(c,Number(node.dataset.version));if(s.busy)return;
    if(a==='refresh')return load(c);if(c.project.status==='archived'||!s.ready)return;
    if(a==='ai'){s.ai=true;s.confirm=false;return readPapers(c);}
    if(a==='previous-draft'&&c.conversation&&s.data?.draft){s.working=s.data.draft;return paint(c);}
    if(a==='close-ai'){s.ai=false;return paint(c);}
    if(a==='manual'&&!['draft','generating'].includes(s.working?.status))return openEditor(c,s.data.active?.body,null);
    if(a==='edit'&&s.working?.status==='draft')return openEditor(c,s.working.body,s.working.version);
    if(a==='close-editor'){s.editor=null;s.editError='';return paint(c);}
    if(a==='confirm'&&s.working?.status==='draft'&&!s.editor){s.confirm=true;paint(c);c.host.querySelector('.pd-confirm')?.focus?.();return;}
    if(a==='confirm-close')return closeConfirm(c);
    if(a==='confirm-send'&&s.confirm&&!s.editor&&s.working?.status==='draft')return mutate(c,url(c.project.id)+'/'+s.working.version+'/confirm','POST',{revision:s.data.revision},'confirm');
    if(a==='cancel'&&['draft','generating'].includes(s.working?.status))return mutate(c,url(c.project.id)+'/'+s.working.version+'/cancel','POST',null,'cancel');
    if(!s.editor)return;const d=s.editor.directions[Number(node.dataset.direction)];
    if(a==='add-direction'&&s.editor.directions.length<8)s.editor.directions.push(blank());
    if(a==='remove-direction'&&s.editor.directions.length>1)s.editor.directions.splice(Number(node.dataset.direction),1);
    if(a==='add-lane'&&d&&d.lanes.length<6)d.lanes.push('');
    if(a==='remove-lane'&&d&&d.lanes.length>1)d.lanes.splice(Number(node.dataset.lane),1);
    paint(c);
  }
  function input(c,event){
    if(!live(c))return;remember();const s=c.s;
    if(event.target.dataset.pdPaper!==undefined){
      const p=s.papers[Number(event.target.dataset.pdPaper)];if(!p)return;
      if(event.target.checked&&s.materials.size>=10&&!s.materials.has(p.paper_id)){event.target.checked=false;s.message='材料最多选择 10 篇';c.host.querySelector('#pd-message').textContent=s.message;}
      else if(event.target.checked)s.materials.add(p.paper_id);else s.materials.delete(p.paper_id);
    }
    const remaining=c.host.querySelector('#pd-remaining');if(remaining)remaining.textContent='剩余 '+(3000-size(s.text))+' 字';
    const unsaved=c.host.querySelector('#pd-unsaved');if(unsaved&&s.editor)unsaved.textContent=JSON.stringify(s.editor)!==s.baseline?'有未保存修改，请先保存草稿再确认。':'正在编辑；保存或取消编辑后再确认。';
    const confirm=Array.from(c.host.querySelectorAll('[data-pd-action]')).find(n=>n.dataset.pdAction==='confirm');if(confirm)confirm.disabled=s.busy||!s.ready||!!s.editor;
  }
  function closeConfirm(c){c.s.confirm=false;paint(c);Array.from(c.host.querySelectorAll('[data-pd-action]')).find(n=>n.dataset.pdAction==='confirm')?.focus?.();}
  function keydown(c,e){
    if(!c.s.confirm)return;
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();closeConfirm(c);}
    if(e.key==='Tab'){
      const buttons=Array.from(c.host.querySelector('.pd-confirm')?.querySelectorAll('button')||[]).filter(n=>!n.disabled);
      if(!buttons.length)return;e.preventDefault();e.stopPropagation();
      const at=buttons.indexOf(e.target),next=e.shiftKey?(at<=0?buttons.length-1:at-1):(at+1)%buttons.length;buttons[next].focus?.();
    }
  }
  function dispose(c){
    if(!c||c.disposed)return;if(live(c))remember();c.disposed=true;stopPoll(c);c.observer?.disconnect();
    for(const job of c.requests){clearTimeout(job.timeout);job.controller.abort();}c.requests.clear();
    for(const [name,handler] of Object.entries(c.handlers))c.host.removeEventListener(name,handler);
    window.removeEventListener?.('pagehide',c.close);window.removeEventListener?.('activity-changed',c.leaveActivity);if(current===c)current=null;
  }
  function unmount(){dispose(current);}
  function mount(host,project,{conversation=false,view}={}){
    unmount();const c={host,project,conversation,s:state(project.id),disposed:false,timer:null,requests:new Set(),load:0,paperLoad:0,historyLoad:0};current=c;c.s.busy=false;c.s.ready=false;c.s.confirm=false;
    c.handlers={click:e=>action(c,e),input:e=>input(c,e),change:e=>input(c,e),submit:e=>{
      if(!['pd-ai-form','pd-editor'].includes(e.target.id))return;e.preventDefault();e.stopPropagation();if(c.s.busy||!c.s.ready||project.status==='archived')return;
      return e.target.id==='pd-ai-form'?submitAI(c):save(c);
    },keydown:e=>keydown(c,e)};
    for(const [name,handler] of Object.entries(c.handlers))host.addEventListener(name,handler);
    c.close=()=>dispose(c);window.addEventListener?.('pagehide',c.close);
    c.panel=host.closest('[data-view-panel]');
    c.leaveActivity=event=>{if(event.detail?.name!==(view||c.panel?.dataset.viewPanel||'projects'))dispose(c);};
    window.addEventListener?.('activity-changed',c.leaveActivity);
    // 外层活动切换可能直接移除 DOM，没有显式 unmount；此时也立即清除计时器与请求。
    if(typeof MutationObserver!=='undefined'){
      c.observer=new MutationObserver(()=>{if(!live(c)||c.panel?.hidden||c.panel?.className.split(' ').includes('hidden'))dispose(c);});
      c.observer.observe(document.body||document,{childList:true,subtree:true});
      if(c.panel)c.observer.observe(c.panel,{attributes:true,attributeFilter:['class','hidden']});
    }
    paint(c);const loaded=load(c);if((c.s.ai||conversation)&&project.status!=='archived')readPapers(c);return loaded;
  }
  async function startDraft(project,text){
    const s=state(project.id);if(project.status==='archived')return;s.text=text;
    try{const result=await request(url(project.id)+'/draft','POST',{mode:'ai',request_id:crypto.randomUUID().replaceAll('-',''),text,materials:[]});
      if(!versionOK(result.direction,project.id))throw Error('服务没有确认起草版本');s.working=result.direction;s.message=result.direction.reason||'';
    }catch(error){s.message='课题已创建，方向起草失败：'+error.message;s.ai=true;}
  }
  function openKnowledgeSetup(){
    const dialog=document.getElementById('kb-focus-dialog');
    if(!dialog||dialog.open)return;
    const opener=document.activeElement;
    const select=dialog.querySelector('#kb-focus-project');
    const host=dialog.querySelector('#kb-project-directions');
    const close=dialog.querySelector('#kb-focus-close');
    const openFolder=dialog.querySelector('#kb-focus-open-folder');
    const view=document.body.dataset.activeView;
    const projects=window.ProjectContext?.getActiveProjects?.()||[];
    const active=window.ProjectContext?.getActiveId?.();
    select.innerHTML=projects.map(project=>`<option value="${esc(project.id)}">${esc(project.title)}</option>`).join('');
    select.parentElement.hidden=!projects.length;
    openFolder.hidden=Boolean(projects.length);
    select.value=projects.find(project=>project.id===active)?.id||projects[0]?.id||'';
    const render=()=>{
      const project=projects.find(row=>row.id===select.value);
      if(project){
        window.ProjectContext?.setActive?.(project.id,{expand:false});
        return mount(host,{...project},{conversation:true,view});
      }
      host.textContent='先打开一个工作区，再设置该工作区的知识库关注内容。';
    };
    const closeDialog=()=>dialog.close();
    const leaveActivity=event=>{if(event.detail?.name!==view&&dialog.open)closeDialog();};
    const afterClose=()=>{
      if(current?.host===host)unmount();
      select.removeEventListener('change',render);
      close.removeEventListener('click',closeDialog);
      openFolder.removeEventListener('click',chooseFolder);
      window.removeEventListener('activity-changed',leaveActivity);
      opener?.focus?.();
    };
    const chooseFolder=()=>{
      closeDialog();window.ProjectContext?.openNewProject?.({mode:'open'});
    };
    dialog.addEventListener('close',afterClose,{once:true});
    select.addEventListener('change',render);
    close.addEventListener('click',closeDialog);
    openFolder.addEventListener('click',chooseFolder);
    window.addEventListener('activity-changed',leaveActivity);
    dialog.showModal();
    render();
  }
  window.ProjectDirections={mount,remember,unmount,startDraft,openKnowledgeSetup};
})();
