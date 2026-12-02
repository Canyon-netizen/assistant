/* 课题文献架：本机库引用、手动阅读与相关性备注；未知写入保留固定请求。 */
(function () {
  'use strict';
  const API='/api/research-projects';
  const READING={unread:'待阅读',reading:'阅读中',read:'已阅读（手动标记）'};
  const STATES={available:'原论文可读取',changed:'标题已变化，请核对身份',missing:'原论文已不存在',unavailable:'原论文库不可读'};
  let host=null,project=null,onChange=null,epoch=0;
  const states=new Map(),bound=new WeakSet();
  const idOK=id=>typeof id==='string'&&/^[a-f0-9]{32}$/.test(id);
  const pidOK=id=>typeof id==='string'&&id.length>0&&id.length<=300&&id===id.trim()&&!/[\u0000-\u001f\u007f]/.test(id);
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const live=()=>host&&document.getElementById('rp-papers')===host;
  const state=()=>states.get(project.id);
  const url=pid=>API+'/'+pid+'/papers';
  function proof(material,pid) {
    const p=material?.packet;
    if(!p||![1,2].includes(p.schema)||p.project_id!==pid||!idOK(pid)||!Number.isSafeInteger(p.project_revision)||p.project_revision<1
        ||!/^[a-f0-9]{64}$/.test(material.sha256||'')||!Array.isArray(p.papers)||p.papers.length<1||p.papers.length>5
        ||new Set(p.papers.map(x=>x?.paper_id)).size!==p.papers.length
        ||p.papers.some((x,n)=>!x||!pidOK(x.paper_id)||x.label!=='L'+(n+1)||x.basis!=='title_abstract_user_note'
          ||typeof x.title!=='string'||typeof x.title_zh!=='string'||typeof x.title_at_add!=='string'
          ||typeof x.abstract!=='string'||x.abstract.length>1500||typeof x.note!=='string'||x.note.length>2000
          ||typeof x.abstract_truncated!=='boolean'||!Object.hasOwn(READING,x.reading_status)))throw Error('文献材料快照无法判读或属于另一课题');
    const result={project_revision:p.project_revision,paper_ids:p.papers.map(x=>x.paper_id),sha256:material.sha256};
    if(p.schema===2){
      if(!Array.isArray(p.excerpts)||p.excerpts.length<1||p.excerpts.length>4||p.excerpts.some((e,n)=>!e
          ||!validSelection(e,result.paper_ids)||e.label!=='E'+(n+1)||e.paper_label!=='L'+(result.paper_ids.indexOf(e.paper_id)+1)
          ||e.basis!=='local_index_excerpt'||!Number.isSafeInteger(e.seq)||e.seq<0||typeof e.section!=='string'||e.section.length>1000
          ||typeof e.text!=='string'||!e.text.trim()||Array.from(e.text).length!==e.end-e.start||!/^[a-f0-9]{64}$/.test(e.excerpt_sha256||''))
          ||new Set(p.excerpts.map(pickKey)).size!==p.excerpts.length)throw Error('原文选段快照无法判读');
      result.excerpts=p.excerpts.map(e=>selection(e));
    }
    return result;
  }
  const selection=e=>Object.fromEntries(['paper_id','chunk_id','start','end','source_sha256'].map(k=>[k,e[k]]));
  const pickKey=e=>JSON.stringify([e.paper_id,e.chunk_id,e.start,e.end]);
  function validSelection(e,ids){return e&&pidOK(e.paper_id)&&ids.includes(e.paper_id)&&Number.isSafeInteger(e.chunk_id)&&e.chunk_id>0
    &&Number.isSafeInteger(e.start)&&Number.isSafeInteger(e.end)&&e.start>=0&&e.end>e.start&&e.end<=1000000&&e.end-e.start<=2400
    &&/^[a-f0-9]{64}$/.test(e.source_sha256||'');}
  function materialHTML(material,pid,label='已保存材料') {
    proof(material,pid);
    return '<details class="pp-material"><summary>'+esc(label)+' · '+material.packet.papers.length+' 篇 · 课题版本 '+material.packet.project_revision+'（固定快照）</summary>'
      +material.packet.papers.map(p=>'<article><strong>'+esc(p.label+' · '+(p.title_zh||p.title))+'</strong><p class="pro-desc">'+esc(p.paper_id)+' · '+esc(p.title)+'</p>'
        +(p.title_at_add!==(p.title_zh||p.title)?'<p class="pro-desc">入架标题：'+esc(p.title_at_add)+'</p>':'')
        +'<p class="pp-note">原摘要：'+esc(p.abstract||'本机没有可读摘要')+(p.abstract_truncated?'（超过 1500 字符，仅带入前段）':'')+'</p>'
        +'<p class="pp-note">用户相关性备注：'+esc(p.note||'未填写')+'</p><p class="pro-desc">'+esc(READING[p.reading_status])+' · 摘要与备注未作全文核查</p></article>').join('')
      +(material.packet.excerpts||[]).map(e=>'<article><strong>'+esc(e.label+' · '+e.paper_label+' · 本机索引文本选段')+'</strong><p class="pro-desc">'+esc(e.section||'未标注小节')+' · 块 '+e.chunk_id+' · 字符 '+e.start+'–'+e.end+'（末端不含）</p><pre class="pp-excerpt-text">'+esc(e.text)+'</pre><p class="pro-desc">未作 PDF 保真或事实核查；不代表全文已读。整块 SHA-256：'+esc(e.source_sha256)+'</p></article>').join('')
      +'<p class="pro-desc">材料 SHA-256：'+esc(material.sha256)+'</p><a class="pp-snapshot-download" download="project-material-'+material.sha256.slice(0,12)+'.json" href="'+esc('data:application/json;charset=utf-8,'+encodeURIComponent(JSON.stringify(material,null,2)))+'">下载这份材料（JSON）</a><p class="pro-desc">可保存到报告材料目录，随报告包保留原文来源。</p></details>';
  }
  async function request(address,method='GET',body) {
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),8000);
    try {
      const res=await fetch(address,{method,signal:controller.signal,...(body?{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await res.json();
      if(!res.ok||data.status!=='ok'){const error=Error(typeof data.detail==='string'?data.detail:data.error||'服务没有确认操作');error.status=res.status;throw error;}
      return data;
    } finally {clearTimeout(timer);}
  }
  function validShelf(s,pid) {
    return s&&s.project_id===pid&&Number.isSafeInteger(s.revision)&&s.revision>0&&['active','archived'].includes(s.project_status)
      &&['ok','unavailable'].includes(s.library_state)&&Array.isArray(s.items)&&s.items.length<=200
      &&new Set(s.items.map(x=>x?.paper_id)).size===s.items.length
      &&s.items.every(x=>x&&x.project_id===pid&&pidOK(x.paper_id)&&typeof x.title_at_add==='string'
        &&typeof x.note==='string'&&x.note.length<=2000&&READING[x.reading_status]&&['active','removed'].includes(x.state)&&STATES[x.paper_state]);
  }
  function validReceipt(r,pid,body) {
    return r&&r.project_id===pid&&r.request_id===body.request_id&&r.paper_id===body.paper_id&&r.action===body.action
      &&typeof r.changed==='boolean'&&typeof r.replayed==='boolean'&&r.project_revision===body.revision+Number(r.changed);
  }
  function remember() {
    if(!live()||!project)return;const s=state();
    const search=host.querySelector('#pp-query');if(search)s.query=search.value;
    const excerptQuery=host.querySelector('#pp-excerpt-query');if(excerptQuery&&s.picker)s.picker.query=excerptQuery.value;
    if(s.picker)s.picker.open=new Set(Array.from(host.querySelectorAll('[data-pp-window]')).filter(n=>n.open).map(n=>n.dataset.ppWindow));
    host.querySelectorAll('[data-pp-note]').forEach(node=>{
      const key=node.dataset.ppNote,d=s.drafts.get(key);
      if(d&&!s.pending){d.note=node.value;const reading=Array.from(host.querySelectorAll('[data-pp-reading]')).find(n=>n.dataset.ppReading===key);if(reading)d.reading_status=reading.value;}
    });
  }
  function paint() {
    if(!live())return;const s=state(),blocked=!s.ready||s.busy||!!s.pending||s.shelf?.project_status!=='active';
    let html='<h3>课题文献架</h3><p class="pro-desc">从本机论文库选入文献，记录为什么与课题相关。阅读状态由你手动维护。移出后可恢复；原论文与摘录保留。</p>';
    html+='<div class="pro-actions"><button type="button" data-pp-action="refresh">重读文献架</button><button type="button" data-pp-action="removed"'+(s.busy?' disabled':'')+'>'+(s.removed?'只看在架文献':'显示含移出文献')+'</button></div>';
    html+='<p role="status" id="pp-message" class="pro-desc">'+esc(s.message)+'</p>';
    if(s.pending)html+='<div class="pp-receipt"><p>本次保存尚未确认，原请求与正文已保留。请查询回执或重试原请求。</p><button type="button" data-pp-action="receipt"'+(s.busy?' disabled':'')+'>查询保存回执</button> <button type="button" data-pp-action="retry"'+(s.busy?' disabled':'')+'>重试原请求</button></div>';
    if(s.shelf?.project_status==='archived')html+='<p class="pro-desc">课题已归档，文献仍可查看；恢复课题后才能修改。</p>';
    html+='<form id="pp-search-form" class="pp-search"><label for="pp-query">检索本机论文标题/摘要</label><input id="pp-query" maxlength="200" value="'+esc(s.query)+'"><button type="submit"'+(s.searching?' disabled':'')+'>检索</button></form>';
    html+='<p role="status" class="pro-desc">'+esc(s.searchMessage)+'</p>';
    html+='<div class="pp-results">'+s.results.map(p=>{
      const saved=s.shelf?.items.find(x=>x.paper_id===p.id),added=saved?.state==='active',removed=saved?.state==='removed';
      return '<article class="pp-result"><span>'+esc(p.title_zh||p.title)+'</span><button type="button" data-pp-action="'+(removed?'restore':'add')+'" data-paper="'+esc(p.id)+'"'+(blocked||added?' disabled':'')+'>'+(added?'已在文献架':removed?'恢复到文献架':'加入此课题')+'</button></article>';
    }).join('')+'</div>';
    if(s.searchKnown&&s.searchTotal>20)html+='<div class="pro-actions"><button type="button" data-pp-action="previous"'+(s.searching||s.offset===0?' disabled':'')+'>上一页</button><span>第 '+(s.offset/20+1)+' 页 · '+s.searchTotal+' 条</span><button type="button" data-pp-action="next"'+(s.searching||s.offset+20>=s.searchTotal?' disabled':'')+'>下一页</button></div>';
    html+='<div class="pp-material-selection"><p>选择 1 至 5 篇在架文献作为背景材料。预览包含原摘要、已保存备注与下方明确选中的索引文本选段。摘要、选段与手动阅读标记不代表全文已核查。</p>'
      +'<button type="button" data-pp-action="preview"'+(blocked||s.previewing||!s.selected.size?' disabled':'')+'>预览所选材料（'+s.selected.size+' 篇）</button>'
      +'<p role="status">'+esc(s.materialMessage)+'</p>'
      +(s.excerpts.size?'<p>已选 '+s.excerpts.size+' 个原文选段（最多 4 个）</p>'+[...s.excerpts.entries()].map(([key,e])=>'<div class="pp-chosen"><span>'+esc(e.paper_id)+' · 块 '+e.chunk_id+' · 字符 '+e.start+'–'+e.end+'</span><button type="button" data-pp-action="excerpt-remove" data-excerpt="'+esc(key)+'"'+(blocked?' disabled':'')+'>取消此选段</button></div>').join(''):'');
    if(s.preview)html+=materialHTML(s.preview,project.id,'预览材料')+'<p>确认后保存固定快照。聊天发送和模型起草会把材料交给当前模型，云端模型也会收到；检索范围仍按聊天设置。后续材料变化请重新选择。</p>'
      +'<div class="pro-actions"><button type="button" data-pp-action="material-chat"'+(blocked?' disabled':'')+'>用这份材料开始课题会话</button><button type="button" data-pp-action="material-plan"'+(blocked?' disabled':'')+'>把这份材料用于下一份计划</button></div>';
    html+='</div>';
    html+='<div class="pp-meeting-bridge pro-actions"><span class="pro-desc">组会汇报与 PPT 已统一归位至「汇报」中心。</span><button type="button" data-pp-action="open-meeting-reports">去汇报台生成组会 PPT →</button></div>';
    html+='<section id="pp-meeting" aria-label="组会汇报包"></section>';
    html+='<section id="pp-matrix"></section><div class="pp-items">';
    if(s.shelf)html+=s.shelf.items.filter(item=>s.removed||item.state==='active').map(item=>{
      const key=item.paper_id,d=s.drafts.get(key),value=d||item,removed=item.state==='removed';
      const open=['available','changed'].includes(item.paper_state);
      let card='<article class="pp-item"><strong>'+esc(item.title||item.title_at_add)+'</strong><p class="pro-desc">'+esc(key)+' · '+esc(STATES[item.paper_state])+(removed?' · 已移出文献架':'')+'</p>';
      if(item.paper_reason)card+='<p class="pro-desc">'+esc(item.paper_reason)+'</p>';
      if(item.paper_state==='changed')card+='<p class="pro-desc">入架标题：'+esc(item.title_at_add)+'</p>';
      if(!removed)card+='<label><input type="checkbox" data-pp-select="'+esc(key)+'"'+(s.selected.has(key)?' checked':'')+(blocked||!open?' disabled':'')+'>选作背景材料 · '+esc(item.title||item.title_at_add)+'</label>';
      card+='<p class="pp-note">'+esc(item.note||'尚未填写相关性备注')+'</p><p class="pro-desc">'+esc(READING[item.reading_status])+'</p>';
      if(d)card+='<label>相关性备注<textarea data-pp-note="'+esc(key)+'" maxlength="2000" rows="3"'+(blocked?' disabled':'')+'>'+esc(value.note)+'</textarea></label><label>阅读状态（手动）<select data-pp-reading="'+esc(key)+'"'+(blocked?' disabled':'')+'>'+Object.entries(READING).map(([k,label])=>'<option value="'+k+'"'+(value.reading_status===k?' selected':'')+'>'+esc(label)+'</option>').join('')+'</select></label>';
      card+='<div class="pro-actions">'+(open?'<button type="button" data-pp-action="read" data-paper="'+esc(key)+'">📖 精读</button><button type="button" data-pp-action="open" data-paper="'+esc(key)+'">论文库详情</button>':'');
      if(open&&!removed)card+='<button type="button" data-pp-action="excerpt-browse" data-paper="'+esc(key)+'"'+(blocked?' disabled':'')+'>选择索引文本选段</button>';
      if(removed)card+='<button type="button" data-pp-action="restore" data-paper="'+esc(key)+'"'+(blocked?' disabled':'')+'>恢复到文献架</button>';
      else card+=(d?'<button type="button" data-pp-action="save" data-paper="'+esc(key)+'"'+(blocked?' disabled':'')+'>保存备注与状态</button><button type="button" data-pp-action="cancel" data-paper="'+esc(key)+'"'+(s.busy||s.pending?' disabled':'')+'>取消修改</button>':'<button type="button" data-pp-action="edit" data-paper="'+esc(key)+'"'+(blocked?' disabled':'')+'>编辑备注与状态</button>')+'<button type="button" data-pp-action="remove" data-paper="'+esc(key)+'"'+(blocked||d?' disabled':'')+'>移出文献架</button>';
      card+='</div>';
      if(s.picker?.paper_id===key)card+=pickerHTML(s,blocked);
      return card+'</article>';
    }).join('')||(s.ready?'<p class="pro-desc">当前范围尚无文献。可从上方本机库检索后加入。</p>':'');
    else html+='<p class="pro-desc">文献清单尚未确认。</p>';
    const previousMatrix = host.querySelector('#pp-matrix');
    const previousMeeting = host.querySelector('#pp-meeting');
    host.innerHTML=html+'</div>';
    const matrixHost = host.querySelector('#pp-matrix');
    if (previousMatrix) matrixHost.replaceWith(previousMatrix);
    window.PaperMatrix?.mount(previousMatrix || matrixHost, project.id, s.shelf?.items || [], s.ready);
    const meetingHost = host.querySelector('#pp-meeting');
    if (previousMeeting) meetingHost.replaceWith(previousMeeting);
    const selected = (s.shelf?.items || [])
      .filter(item => s.selected.has(item.paper_id) && item.state === 'active'
        && ['available', 'changed'].includes(item.paper_state))
      .map(item => item.paper_id);
    window.GroupMeeting?.mount(previousMeeting || meetingHost, project.id, selected);
  }
  function pickerHTML(s,blocked){
    const p=s.picker;
    return '<section class="pp-excerpt-picker"><h4>选择索引文本选段</h4><p class="pro-desc">来自本机索引，可能有提取缺陷，也可能包含本机生成的摘要。每个窗口最多 2400 字符，选择前请核对；长块可用原文关键词定位。</p>'
      +'<form data-pp-excerpt-form="true" class="pp-search"><label for="pp-excerpt-query">索引文本关键词（区分大小写）</label><input id="pp-excerpt-query" maxlength="160" value="'+esc(p.query)+'"><button type="submit"'+(blocked||p.busy?' disabled':'')+'>读取选段</button></form><p role="status">'+esc(p.message)+'</p>'
      +p.items.map((e,n)=>'<details class="pp-text-window" data-pp-window="'+esc(pickKey(e.selection))+'"'+(p.open.has(pickKey(e.selection))?' open':'')+'><summary>'+esc('块 '+e.selection.chunk_id+' · '+(e.section||'未标注小节')+' · 字符 '+e.selection.start+'–'+e.selection.end)+'</summary><label><input type="checkbox" data-pp-excerpt="'+n+'"'+(s.excerpts.has(pickKey(e.selection))?' checked':'')+(blocked||p.busy?' disabled':'')+'>块 '+e.selection.chunk_id+' · '+esc(e.section||'未标注小节')+' · 字符 '+e.selection.start+'–'+e.selection.end+(e.windowed?'（该块的部分窗口）':'')+'</label><pre class="pp-excerpt-text">'+esc(e.text)+'</pre><div class="pro-actions">'+(e.selection.start>0?'<button type="button" data-pp-action="excerpt-window" data-chunk="'+e.selection.chunk_id+'" data-start="'+Math.max(0,e.selection.start-2400)+'"'+(blocked||p.busy?' disabled':'')+'>该块前一段</button>':'')+(e.selection.end<e.source_chars?'<button type="button" data-pp-action="excerpt-window" data-chunk="'+e.selection.chunk_id+'" data-start="'+e.selection.end+'"'+(blocked||p.busy?' disabled':'')+'>该块后一段</button>':'')+'</div></details>').join('')
      +(p.total>8?'<div class="pro-actions"><button type="button" data-pp-action="excerpt-previous"'+(blocked||p.busy||p.offset===0?' disabled':'')+'>前一页原文</button><span>匹配 '+p.total+' 个索引块</span><button type="button" data-pp-action="excerpt-next"'+(blocked||p.busy||p.offset+8>=p.total?' disabled':'')+'>后一页原文</button></div>':'')+'</section>';
  }
  async function browseExcerpts(key,offset=0,window=null){
    const s=state(),pid=project.id,token=epoch;
    if(!s.ready||s.busy||s.pending||s.shelf.project_status!=='active')return;
    if(!s.picker||s.picker.paper_id!==key)s.picker={paper_id:key,query:'',offset:0,load:0,busy:false,items:[],total:0,message:'',open:new Set()};
    const p=s.picker,requestToken=++p.load,query=p.query;
    p.busy=true;p.items=[];p.total=0;p.offset=offset;p.message='正在读取本机索引文本…';paint();
    try{
      const data=(await request(url(pid)+'/excerpts?paper_id='+encodeURIComponent(key)+'&q='+encodeURIComponent(query)+'&offset='+offset+(window?'&chunk_id='+window.chunk_id+'&start='+window.start:''))).excerpts;
      if(token!==epoch||s.picker!==p||requestToken!==p.load||!live())return;
      if(!data||data.project_id!==pid||data.paper_id!==key||data.project_revision!==s.shelf.revision||data.query!==query||data.offset!==offset
          ||!['available','no_chunks','no_match'].includes(data.state)||!Number.isSafeInteger(data.total)||data.total<0||!Array.isArray(data.items)||data.items.length>8
          ||data.items.some(e=>!e||!validSelection(e.selection,[key])||typeof e.text!=='string'||Array.from(e.text).length!==e.selection.end-e.selection.start
            ||typeof e.section!=='string'||typeof e.windowed!=='boolean'||!Number.isSafeInteger(e.source_chars)||e.source_chars<e.selection.end||e.source_chars>1000000||!Number.isSafeInteger(e.seq)||e.seq<0))throw Error('选段身份、版本或原文边界无法确认；请重读文献架');
      p.items=data.items;p.total=data.total;p.message=data.state==='no_chunks'?'该论文没有可用索引文本块；可继续使用摘要背景。':data.state==='no_match'?'本次原文关键词没有命中，可调整关键词。':'已读取原文窗口，勾选后再预览确认材料。尚未调用模型。';
    }catch(error){if(token===epoch&&s.picker===p&&requestToken===p.load&&live())p.message='原文读取未确认：'+error.message;}
    finally{if(token===epoch&&s.picker===p&&requestToken===p.load&&live()){p.busy=false;paint();}}
  }
  function invalidate(s){s.preview=null;s.previewLoad++;s.previewing=false;s.materialMessage='材料选择已变化，请重新预览。';}
  async function load() {
    if(!live())return;remember();const pid=project.id,token=epoch,s=state(),requestToken=++s.load;
    if(s.picker){s.picker.load++;s.picker.busy=false;s.picker=null;}
    s.ready=false;s.message='正在读取课题文献…';paint();
    try {
      const data=await request(url(pid)+'?include_removed=true');
      if(token!==epoch||requestToken!==s.load||!live())return;
      if(!validShelf(data.shelf,pid))throw Error('文献清单与课题身份不一致或字段无法判读');
      s.shelf=data.shelf;s.ready=true;s.message=data.shelf.library_state==='unavailable'?'文献记录已读取；原论文库不可读：'+(data.shelf.library_reason||'原因未知'):'已读取保存的文献、备注与手动状态。';
      if(s.preview){s.preview=null;s.materialMessage='清单已重读，请重新预览确认材料。';}
      s.previewLoad++;s.previewing=false;
      s.selected=new Set([...s.selected].filter(key=>data.shelf.items.some(i=>i.paper_id===key&&i.state==='active')));
      s.excerpts=new Map([...s.excerpts].filter(([,e])=>s.selected.has(e.paper_id)));
    } catch(error){if(token!==epoch||requestToken!==s.load||!live())return;s.message='读取未确认：'+error.message+'。保留原草稿；当前清单不可用于修改。';}
    paint();
  }
  async function search(offset=0) {
    remember();const s=state(),pid=project.id,token=epoch,requestToken=++s.searchLoad;
    if(s.query.length>200){s.searchMessage='检索文本最多 200 字符。';paint();return;}
    s.searching=true;s.results=[];s.searchKnown=false;s.searchMessage='正在检索本机库…';s.offset=offset;paint();
    try {
      const data=await request(url(pid)+'/search?q='+encodeURIComponent(s.query)+'&offset='+offset);
      if(token!==epoch||requestToken!==s.searchLoad||!live())return;
      if(data.degraded||data.db_exists===false)throw Error(data.degraded_reason||'本机库不可读');
      if(data.project_id!==pid||!Array.isArray(data.papers)||data.papers.some(p=>!p||!pidOK(p.id)||typeof p.title!=='string')
          ||!Number.isSafeInteger(data.total)||data.total<0)throw Error('论文检索结果无法判读');
      s.results=data.papers;s.searchTotal=data.total;s.searchKnown=true;
      s.searchMessage=(data.papers.length?'标题/摘要原文片段匹配：'+data.total+' 条。':'本次标题/摘要没有命中；可调整关键词或在论文库导入文献。')+(data.metadata_zh_search==='unavailable'?' 中文元数据检索不可用，当前仅检索原标题与摘要。':'');
    } catch(error){if(token===epoch&&requestToken===s.searchLoad&&live())s.searchMessage='检索失败：'+error.message;}
    finally {if(token===epoch&&requestToken===s.searchLoad&&live()){s.searching=false;paint();}}
  }
  async function submit(queryReceipt=false) {
    const pid=project.id,s=state(),body=s.pending;
    if(!body||s.busy)return;let confirmed=false;s.busy=true;s.message='正在确认文献变更…';paint();
    try {
      const data=await request(queryReceipt?url(pid)+'/requests/'+body.request_id:url(pid)+'/changes',queryReceipt?'GET':'POST',queryReceipt?null:body);
      if(!validReceipt(data.receipt,pid,body))throw Error('保存回执与原课题或请求不一致');
      confirmed=true;s.pending=null;s.drafts.delete(body.paper_id);s.message='文献变更已确认。';
      if(project?.id===pid&&live()) {
        const mounted=epoch;
        await onChange?.({project_id:pid,previous_revision:body.revision,revision:data.receipt.project_revision});
        if(mounted===epoch&&project?.id===pid&&live())await load();
      }
    } catch(error) {
      if(!queryReceipt&&[404,409,422].includes(error.status))s.pending=null;
      s.message=confirmed?'文献已保存；后续读取失败：'+error.message:'保存未确认：'+error.message+'。原草稿保留；版本冲突请重读后取消旧编辑，再核对最新内容。';
    } finally {s.busy=false;if(project?.id===pid&&live())paint();}
  }
  async function previewMaterial() {
    const s=state(),pid=project.id,token=epoch,requestToken=++s.previewLoad;
    if(!s.ready||s.busy||s.pending||s.previewing||s.shelf.project_status!=='active')return;
    const ids=[...s.selected],version=s.shelf.revision;
    if(ids.length<1||ids.length>5){s.materialMessage='请选择 1 至 5 篇文献。';paint();return;}
    s.preview=null;s.previewing=true;s.materialMessage='正在读取已保存的材料…';paint();
    try {
      const data=await request(url(pid)+'/context/preview','POST',{project_revision:version,paper_ids:ids,...(s.excerpts.size?{excerpts:[...s.excerpts.values()].map(selection)}:{})});
      if(token!==epoch||requestToken!==s.previewLoad||!live())return;
      const checked=proof(data.material,pid);
      if(checked.project_revision!==version||JSON.stringify(checked.paper_ids)!==JSON.stringify(ids)||JSON.stringify(checked.excerpts||[])!==JSON.stringify([...s.excerpts.values()].map(selection)))throw Error('材料预览与原选择或版本不一致');
      s.preview=data.material;s.materialMessage='预览已读取；核对原摘要、备注和选段后再选择会话或计划。尚未调用模型。';
    } catch(error){if(token===epoch&&requestToken===s.previewLoad&&live())s.materialMessage='预览未确认：'+error.message;}
    finally {if(token===epoch&&requestToken===s.previewLoad&&live()){s.previewing=false;paint();}}
  }
  function change(action,key,extra={}) {
    const s=state();if(!s.ready||s.busy||s.pending||s.shelf.project_status!=='active')return;
    s.pending={request_id:crypto.randomUUID().replaceAll('-',''),revision:s.shelf.revision,action,paper_id:key,...extra};
    return submit();
  }
  async function action(event) {
    const button=event.target.closest('[data-pp-action]');if(!button||!live())return;event.stopPropagation();remember();
    const s=state(),a=button.dataset.ppAction,key=button.dataset.paper;
    if(a==='refresh')return load();
    if(a==='receipt'||a==='retry')return submit(a==='receipt');
    if(a==='removed'){if(s.busy)return;s.removed=!s.removed;return load();}
    if(a==='previous'||a==='next')return search(s.offset+(a==='next'?20:-20));
    if(a==='preview')return previewMaterial();
    if(a==='excerpt-browse')return browseExcerpts(key);
    if(a==='excerpt-window')return s.picker&&browseExcerpts(s.picker.paper_id,0,{chunk_id:Number(button.dataset.chunk),start:Number(button.dataset.start)});
    if(a==='excerpt-previous'||a==='excerpt-next')return s.picker&&browseExcerpts(s.picker.paper_id,s.picker.offset+(a==='excerpt-next'?8:-8));
    if(a==='excerpt-remove'){if(s.busy||s.pending)return;s.excerpts.delete(button.dataset.excerpt);invalidate(s);return paint();}
    if(a==='material-chat'||a==='material-plan') {
      if(!s.preview||!s.ready||s.busy||s.pending||s.shelf.project_status!=='active')return;
      try {
        if(a==='material-chat')await window.ProjectChat.start(project,s.preview);
        else {window.ProjectPlans.useLiterature(project.id,s.preview);s.materialMessage='已带入下一份计划；请在计划区选择手工编写或模型起草。尚未调用模型。';paint();}
      } catch(error){s.materialMessage='材料交接未确认：'+error.message;paint();}return;
    }
    if(a==='open-meeting-reports'){
      const selectedIds=(s.shelf?.items||[]).filter(x=>s.selected.has(x.paper_id)&&x.state==='active'&&['available','changed'].includes(x.paper_state)).map(x=>x.paper_id);
      const ctx={projectId:project.id,selectedPaperIds:selectedIds};
      try{
        if(window.ProactiveClient?.openReports)await window.ProactiveClient.openReports('meeting',ctx);
        else if(window.ProactiveClient?.openTab)await window.ProactiveClient.openTab('meeting',ctx);
        else if(window.ProactiveClient?.switchTab)await window.ProactiveClient.switchTab('meeting',ctx);
        else if(window.ResearchShell?.open)window.ResearchShell.open('reports');
        else throw Error('汇报中心暂未就绪');
      }catch(error){s.message='打开汇报台失败：'+error.message;paint();}return;
    }
    const item=s.shelf?.items.find(x=>x.paper_id===key);
    if(a==='read'&&item&&['available','changed'].includes(item.paper_state)){
      try{
        if(window.ReadingWorkbench?.openPaper){
          if(window.ResearchShell?.open)window.ResearchShell.open('reading');
          else window.Chat?.setActivity?.('reading');
          await window.ReadingWorkbench.openPaper(key);
        }else if(window.Papers?.openPaper){
          await window.Papers.openPanel?.();await window.Papers.openPaper(key);
        }else throw Error('精读工作台暂未就绪');
      }catch(error){s.message='打开精读失败：'+error.message;paint();}return;
    }
    if(a==='open'&&item&&['available','changed'].includes(item.paper_state)){
      try {await window.Papers.openPanel();await window.Papers.openPaper(key);}
      catch(error){s.message='打开论文失败：'+error.message;paint();}return;
    }
    if(!s.ready||s.busy||s.pending)return;
    if(a==='edit'&&item){s.drafts.set(key,{note:item.note,reading_status:item.reading_status,revision:s.shelf.revision});return paint();}
    if(a==='cancel'){s.drafts.delete(key);return paint();}
    if(a==='save'&&s.drafts.has(key)){const d=s.drafts.get(key);return change('edit',key,{revision:d.revision,note:d.note,reading_status:d.reading_status});}
    if(['add','remove','restore'].includes(a))return change(a,key);
  }
  function mount(container,p,changed) {
    remember();host=container;project=p;onChange=changed;epoch++;
    if(!container||!idOK(p?.id))return;
    if(!states.has(p.id))states.set(p.id,{shelf:null,ready:false,removed:false,query:'',results:[],searchMessage:'',searchKnown:false,searching:false,searchTotal:0,offset:0,message:'',drafts:new Map(),pending:null,busy:false,load:0,searchLoad:0,selected:new Set(),preview:null,previewLoad:0,previewing:false,materialMessage:'',excerpts:new Map(),picker:null});
    // 新挂载使旧检索失效；旧写入仍属于原课题，未知回执保留。
    state().searching=false;
    state().previewing=false;
    if(state().picker){state().picker.load++;state().picker.busy=false;}
    if(!bound.has(host)){bound.add(host);
    host.addEventListener('click',event=>action(event));
    host.addEventListener('submit',event=>{event.preventDefault();event.stopPropagation();remember();return Object.hasOwn(event.target.dataset||{},'ppExcerptForm')&&state().picker?browseExcerpts(state().picker.paper_id):search();});
    host.addEventListener('input',remember);host.addEventListener('change',event=>{
      remember();const index=event.target.dataset?.ppExcerpt;
      if(index!==undefined&&live()){
        event.stopPropagation();const s=state(),e=s.picker?.items[Number(index)];
        if(!e||s.busy||s.pending||s.picker.busy)return;
        if(event.target.checked){
          if(s.excerpts.size>=4||(!s.selected.has(e.selection.paper_id)&&s.selected.size>=5)){s.materialMessage='最多选择 4 个选段、5 篇文献；请先取消已有选择。';paint();return;}
          s.selected.add(e.selection.paper_id);s.excerpts.set(pickKey(e.selection),e.selection);
        }else s.excerpts.delete(pickKey(e.selection));
        invalidate(s);paint();return;
      }
      const key=event.target.dataset?.ppSelect;
      if(!key||!live())return;event.stopPropagation();const s=state();
      if(s.busy||s.pending)return;
      if(event.target.checked)s.selected.add(key);else{s.selected.delete(key);s.excerpts=new Map([...s.excerpts].filter(([,e])=>e.paper_id!==key));}
      invalidate(s);paint();
    });
    }
    paint();return load();
  }
  window.ProjectPapers={mount,remember,proof,materialHTML};
})();
