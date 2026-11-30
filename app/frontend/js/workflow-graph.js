/* 真实 steps/depends_on 的可视化编辑；执行仍由工作流引擎负责。 */
(function () {
  'use strict';
  const clone = x => JSON.parse(JSON.stringify(x));
  const object = x => x && typeof x === 'object' && !Array.isArray(x);
  const types = ['skill', 'prompt', 'human', 'agent'];
  const academicSkills = {
    scoop_audit: ['竞品防撞车', {idea_title:'研究构想', our_idea:'请填写核心机制与约束'}],
    metric_freeze: ['指标冻结', {title:'实验方案', primary_metrics:'请填写主指标'}],
    human_eval_kit: ['人工盲评', {mode:'generate', title:'对照盲评'}],
    workspace_handoff: ['工作区交接', {project_title:'科研课题', objective:'请填写交接目标'}],
    arxiv_search: ['arXiv 检索', {query:'retrieval augmented generation', max_results:5}],
    semantic_scholar: ['Semantic Scholar', {action:'search', query:'retrieval augmented generation'}],
    citation_check: ['引用规则核查', {text:'请填写待核查的引文或原稿'}],
    bibtex_manager: ['BibTeX 管理', {input:'./refs.bib', dedupe:true}],
    experiment_compare: ['实验结果对比', {papers:['./paper-a.pdf','./paper-b.pdf']}],
    experiment_viz: ['实验可视化', {input:'./metrics.csv', x:'epoch', y:'accuracy'}],
    sympy_solve: ['符号方程求解', {equation:'x**2-4'}],
    python_sandbox: ['Python 沙箱', {code:'print(sum(range(10)))'}],
    paper_evidence_audit: ['论文证据审计', {path:'./draft.md'}],
  };
  const pluginLabels = new Map(Object.entries(academicSkills).map(([name,[label]])=>[name,label]));
  const unavailablePlugins = new Set();
  let pluginCatalog;
  function loadPluginCatalog() {
    pluginCatalog ??= (async () => {
      try {
        const response=await fetch('/api/academic-plugins/catalog');
        if(!response.ok) throw new Error('插件目录不可用');
        const data=await response.json();
        if(!Array.isArray(data.groups)) throw new Error('插件目录无法判读');
        for(const group of data.groups) for(const plugin of group.plugins || []) {
          if(!nameOK(plugin.name)) continue;
          if(plugin.available === false) {
            unavailablePlugins.add(plugin.name);
            pluginLabels.delete(plugin.name);
          } else if(!unavailablePlugins.has(plugin.name)) {
            pluginLabels.set(plugin.name, plugin.label || plugin.name);
          }
        }
      } catch { pluginCatalog=null; }
    })();
    return pluginCatalog;
  }
  const kind = step => step.type || (step.skill ? 'skill' : step.prompt ? 'prompt' : 'human');
  const nameOK = id => typeof id === 'string' && /^[A-Za-z][A-Za-z0-9_-]{0,79}$/.test(id);
  const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function stepReference(id, flags) {
    const escaped = id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return new RegExp('(\\$\\{\\s*steps\\.)' + escaped + '(?=(?:\\.[^}]*)?\\s*\\})', flags);
  }
  function refs(value, id) {
    const pattern = stepReference(id);
    const contains = item => typeof item === 'string' ? pattern.test(item)
      : Array.isArray(item) ? item.some(contains) : object(item) && Object.values(item).some(contains);
    return contains(value);
  }
  function rename(value, old, id) {
    const pattern = stepReference(old, 'g');
    const replace = item => {
      if (typeof item === 'string') return item.replace(pattern, (_, prefix) => prefix + id);
      if (Array.isArray(item)) return item.map(replace);
      if (object(item)) return Object.fromEntries(Object.entries(item).map(([k,v])=>[k,replace(v)]));
      return item;
    };
    return replace(value);
  }
  function checkGraph(steps) {
    if (!Array.isArray(steps) || !steps.length || steps.length > 200) throw new Error('流程须有 1 至 200 个步骤');
    const ids=new Set();
    for(const step of steps) {
      if (!object(step) || !nameOK(step.id) || ids.has(step.id)) throw new Error('节点 ID 须有效且不能重复');
      if (!types.includes(kind(step)) && kind(step)!=='bridge') throw new Error('本引擎不支持此节点类型');
      ids.add(step.id);
    }
    const depths=new Map(), visiting=new Set(), byId=new Map(steps.map(step=>[step.id,step]));
    function visit(step) {
      if(depths.has(step.id)) return depths.get(step.id);
      if(visiting.has(step.id)) throw new Error('依赖会形成环');
      const deps=step.depends_on || [];
      if(!Array.isArray(deps) || deps.some(d=>!ids.has(d)) || new Set(deps).size!==deps.length) throw new Error('依赖须存在且不能重复');
      visiting.add(step.id);
      const depth=Math.max(-1,...deps.map(id=>visit(byId.get(id))))+1;
      visiting.delete(step.id); depths.set(step.id,depth);
      return depth;
    }
    steps.forEach(visit);
    return depths;
  }
  class Model {
    constructor(spec) {
      this.spec=clone(spec); this.spec.steps=this.spec.steps || this.spec.nodes;
      const depths=checkGraph(this.spec.steps);
      if(this.spec.editor!==undefined && !object(this.spec.editor)) throw new Error('editor 字段须为对象；请在 YAML 中调整');
      if(this.spec.editor?.layout!==undefined && !object(this.spec.editor.layout)) throw new Error('editor.layout 字段须为对象；请在 YAML 中调整');
      this.positions=new Map(); this.version=0;
      const layout=this.spec.editor?.layout || {}, rows=new Map();
      this.spec.steps.forEach(s=>{
        const p=Object.hasOwn(layout,s.id) ? layout[s.id] : null;
        const column=depths.get(s.id), row=rows.get(column) || 0;
        this.positions.set(s.id,p && Number.isFinite(p.x) && Number.isFinite(p.y) ? {x:p.x,y:p.y} : {x:40+column*280,y:40+row*160});
        rows.set(column,row+1);
      });
    }
    step(id) { const s=this.spec.steps.find(s=>s.id===id); if(!s) throw new Error('节点不存在'); return s; }
    edges() { return this.spec.steps.flatMap(s=>(s.depends_on || []).map(from=>({from,to:s.id}))); }
    move(id,x,y,snap=true) {
      this.step(id); if(!Number.isFinite(x)||!Number.isFinite(y)) throw new Error('坐标须为有限数值');
      this.positions.set(id,{x:snap?Math.round(x/20)*20:x,y:snap?Math.round(y/20)*20:y}); this.version++;
    }
    makeStep(type, academic) {
      if(!types.includes(type)) throw new Error('节点类型尚未实现');
      if(this.spec.steps.length>=200) throw new Error('最多 200 个节点');
      let n=1; while(this.spec.steps.some(s=>s.id==='step_'+n))n++;
      const step={id:'step_'+n,type};
      if(type==='skill') Object.assign(step,academic ? {skill:'arxiv_search',params:clone(academicSkills.arxiv_search[1])}
        : {skill:'unit_convert',params:{value:25,from_unit:'cm',to_unit:'m'}});
      if(type==='prompt') step.prompt='请根据已有证据撰写研究摘要。';
      if(type==='human') step.prompt='请核对上一步的证据后确认。';
      if(type==='agent') Object.assign(step,{agent:'fact_checker',task:'核对上游结论中的引用。'});
      return step;
    }
    add(type,x=40,y=40,academic=false) {
      if(!Number.isFinite(x)||!Number.isFinite(y)) throw new Error('坐标须为有限数值');
      const step=this.makeStep(type,academic);
      this.spec.steps.push(step); this.move(step.id,x,y); return step.id;
    }
    insertAfter(stepId,type='skill',reparent=true) {
      this.step(stepId);
      const step=this.makeStep(type,true), steps=clone(this.spec.steps);
      step.depends_on=[stepId];
      if(reparent) for(const downstream of steps) {
        if(!downstream.depends_on?.includes(stepId)) continue;
        // 直接读取原节点产出时保留原依赖，同时要求新节点先完成。
        downstream.depends_on=refs(downstream,stepId)
          ? [...downstream.depends_on,step.id]
          : downstream.depends_on.map(dep=>dep===stepId?step.id:dep);
      }
      steps.splice(steps.findIndex(s=>s.id===stepId)+1,0,step);
      checkGraph(steps);
      const {x,y}=this.positions.get(stepId), nextX=x+280;
      const positions=[...this.positions.values()];
      const occupied=row=>positions.some(p=>Math.abs(p.x-nextX)<220 && Math.abs(p.y-row)<96);
      let nextY=y;
      for(let iter=0;iter<200 && occupied(nextY);iter++) {
        const shifted=nextY+120;
        if(shifted===nextY) break;
        nextY=shifted;
      }
      if(occupied(nextY)) {
        // 200 个间距大于碰撞直径的候选点，每个旧节点最多占一个。
        nextY=40;
        for(let iter=0;iter<200 && occupied(nextY);iter++) nextY+=200;
      }
      this.spec.steps=steps;this.move(step.id,nextX,nextY,false);
      return step.id;
    }
    connect(from,to) {
      this.step(from); this.step(to);
      if(from===to) throw new Error('不能连接到自身');
      if((this.step(to).depends_on || []).includes(from)) throw new Error('依赖已存在');
      const steps=clone(this.spec.steps); steps.find(s=>s.id===to).depends_on=[...(this.step(to).depends_on || []),from];
      checkGraph(steps); this.spec.steps=steps; this.version++;
    }
    disconnect(from,to) { const step=this.step(to); step.depends_on=(step.depends_on || []).filter(d=>d!==from); this.version++; }
    update(id,candidate) {
      const steps=clone(this.spec.steps), index=steps.findIndex(s=>s.id===id);
      if(index<0) throw new Error('节点不存在');
      steps[index]=clone(candidate);
      if(candidate.id!==id) steps.forEach(s=>{if(s.depends_on)s.depends_on=s.depends_on.map(d=>d===id?candidate.id:d);});
      checkGraph(steps);
      this.spec.steps=steps;
      if(candidate.id!==id) {
        this.spec=rename(this.spec,id,candidate.id);
        this.positions.set(candidate.id,this.positions.get(id));this.positions.delete(id);
        if(this.spec.editor?.layout) { this.spec.editor.layout[candidate.id]=this.spec.editor.layout[id];delete this.spec.editor.layout[id]; }
      }
      this.version++; return candidate.id;
    }
    remove(id) {
      this.step(id);
      if(this.spec.steps.length===1) throw new Error('至少保留一个步骤');
      const remaining={...this.spec,steps:this.spec.steps.filter(s=>s.id!==id)};delete remaining.nodes;
      if(refs(remaining,id)) throw new Error('其他字段仍引用此节点的结果，请先修改引用');
      this.spec.steps=this.spec.steps.filter(s=>s.id!==id);
      this.spec.steps.forEach(s=>{if(s.depends_on)s.depends_on=s.depends_on.filter(d=>d!==id);});
      this.positions.delete(id); if(this.spec.editor?.layout) delete this.spec.editor.layout[id]; this.version++;
    }
    reorder(id,delta) {
      const steps=this.spec.steps,index=steps.findIndex(s=>s.id===id),target=index+delta;
      if(index<0 || target<0 || target>=steps.length) return;
      [steps[index],steps[target]]=[steps[target],steps[index]];this.version++;
    }
    export() {
      const spec=clone(this.spec); if(spec.nodes) spec.nodes=clone(spec.steps);
      const positions=Object.fromEntries([...this.positions].map(([id,p])=>[id,{...(object(spec.editor?.layout?.[id])?spec.editor.layout[id]:{}),...p}]));
      spec.editor={...(spec.editor || {}),layout:{...(spec.editor?.layout || {}),...positions}};
      return spec;
    }
  }
  class Viewport {
    constructor(viewport,world,onChange=()=>{}) { Object.assign(this,{viewport,world,onChange,scale:1,tx:0,ty:0}); }
    screenToWorld(x,y) { const r=this.viewport.getBoundingClientRect();return {x:(x-r.left-(this.viewport.clientLeft||0)-this.tx)/this.scale,y:(y-r.top-(this.viewport.clientTop||0)-this.ty)/this.scale}; }
    apply() { this.world.style.transform=`translate(${this.tx}px, ${this.ty}px) scale(${this.scale})`;this.onChange(this.scale); }
    pan(dx,dy) { this.tx+=dx;this.ty+=dy;this.apply(); }
    zoom(factor,x,y) {
      const next=Math.max(.25,Math.min(2.5,this.scale*factor)),r=this.viewport.getBoundingClientRect();
      const px=x-r.left-(this.viewport.clientLeft||0),py=y-r.top-(this.viewport.clientTop||0);
      this.tx=px-(px-this.tx)*next/this.scale;this.ty=py-(py-this.ty)*next/this.scale;this.scale=next;this.apply();
    }
    fit(positions) {
      if(!positions.length)return;
      const r=this.viewport.getBoundingClientRect(),left=Math.min(...positions.map(p=>p.x)),top=Math.min(...positions.map(p=>p.y));
      const width=Math.max(...positions.map(p=>p.x+220))-left,height=Math.max(...positions.map(p=>p.y+96))-top;
      this.scale=Math.max(.25,Math.min(2.5,(r.width-60)/width,(r.height-60)/height));
      this.tx=(r.width-width*this.scale)/2-left*this.scale;this.ty=(r.height-height*this.scale)/2-top*this.scale;this.apply();
    }
  }
  class Editor {
    constructor(host,spec,onChange=()=>{}) {
      this.host=host;this.model=new Model(spec);this.onChange=onChange;this.selected=null;this.pending=null;this.drafts=new Map();this.busy=false;this.listeners=[];
      this.useAcademicDefaults=!this.model.spec.steps.every(step=>step.skill==='unit_convert');
      this.arrow='wf-arrow-'+Math.random().toString(36).slice(2);
      host.innerHTML=`<div class="wf-graph-tools">${types.map(t=>`<button type="button" draggable="true" data-wf-add="${t}">＋ ${t==='skill'?'技能':t==='prompt'?'模型步骤':t==='human'?'人工确认':'核查 Agent'}</button>`).join('')}
        <button type="button" data-wf-zoom="out" aria-label="缩小画布">−</button><span class="wf-graph-scale">100%</span>
        <button type="button" data-wf-zoom="in" aria-label="放大画布">＋</button><button type="button" data-wf-zoom="fit">适应画布</button></div>
        <p class="wf-editor-hint">拖动标题移动节点；从右侧输出端口拖到左侧输入端口建立依赖，也可依次点击端口。依赖不会自动绑定参数，需在属性中引用上游结果。</p>
        <div class="wf-graph-grid"><div class="wf-graph-viewport" tabindex="0" aria-label="工作流画布"><div class="wf-graph-world"><svg class="wf-graph-edges"></svg><div class="wf-graph-nodes"></div></div></div>
        <aside class="wf-graph-inspector" aria-label="节点属性"></aside></div><p class="wf-graph-message" role="status">画布编辑不会执行节点。</p>`;
      this.vp=host.querySelector('.wf-graph-viewport');this.world=host.querySelector('.wf-graph-world');this.nodes=host.querySelector('.wf-graph-nodes');this.svg=host.querySelector('.wf-graph-edges');this.inspector=host.querySelector('.wf-graph-inspector');
      this.view=new Viewport(this.vp,this.world,s=>{host.querySelector('.wf-graph-scale').textContent=Math.round(s*100)+'%';});
      this.bind();this.render();this.view.fit([...this.model.positions.values()]);
    }
    message(text) { this.host.querySelector('.wf-graph-message').textContent=text; }
    capture() {
      const field=this.inspector.querySelector('textarea');
      if(field&&this.selected) {
        // 与展示时的版本比较；不能用刚被连线改过的模型反推用户有没有编辑。
        if(field.value!==this.inspectorBaseline)this.drafts.set(this.selected,field.value);
        else this.drafts.delete(this.selected);
      }
    }
    syncDependencyDraft(from,to,remove=false) {
      const raw=this.drafts.get(to);if(raw===undefined)return;
      try { const step=JSON.parse(raw),deps=Array.isArray(step.depends_on)?step.depends_on:[];
        step.depends_on=remove?deps.filter(d=>d!==from):[...new Set([...deps,from])];
        this.drafts.set(to,JSON.stringify(step,null,2));
      } catch { /* 无效 JSON 草稿保持原文，由属性/保存入口给出错误。 */ }
    }
    syncRenameDrafts(old,id) {
      if(old===id)return;
      for(const [key,raw] of this.drafts) {
        try { const step=rename(JSON.parse(raw),old,id);if(Array.isArray(step.depends_on))step.depends_on=step.depends_on.map(d=>d===old?id:d);this.drafts.set(key,JSON.stringify(step,null,2)); }
        catch { /* 尚未完成的 JSON 不重写，保存入口会保留并报告。 */ }
      }
    }
    flushDrafts() {
      this.capture();
      for(const [id] of [...this.drafts]) {
        const raw=this.drafts.get(id);
        if(!this.model.spec.steps.some(s=>s.id===id))continue;
        if(raw===JSON.stringify(this.model.step(id),null,2))continue;
        const next=this.model.update(id,JSON.parse(raw));
        if(this.selected===id)this.selected=next;
        this.drafts.delete(id);this.syncRenameDrafts(id,next);this.changed();
      }
      this.render();
    }
    applyInspector() {
      const field=this.inspector.querySelector('textarea');if(!field||!this.selected)return;
      const raw=field.value;this.capture();
      if(raw===JSON.stringify(this.model.step(this.selected),null,2))return;
      const old=this.selected;this.selected=this.model.update(old,JSON.parse(raw));this.drafts.delete(old);this.syncRenameDrafts(old,this.selected);this.changed();this.render();
    }
    changed() { this.onChange();this.message('画布有未应用的修改；保存或校验前会同步到 YAML。'); }
    pluginOptions(skill) {
      const current = unavailablePlugins.has(skill)
        ? `<option value="" disabled selected>当前插件不可用（${escape(skill)}）</option>`
        : `<option value="${escape(skill)}">${escape(skill)}</option>`;
      return [current, ...[...pluginLabels]
        .filter(([name])=>name!==skill)
        .map(([name,label])=>`<option value="${escape(name)}">${escape(label)} · ${escape(name)}</option>`)
      ].join('');
    }
    changePlugin(skill) {
      if(!pluginLabels.has(skill)) return;
      const field=this.inspector.querySelector('textarea');
      this.capture();
      const step=JSON.parse(field.value);
      if(skill===step.skill) return;
      step.type='skill';step.skill=skill;
      step.params=Object.hasOwn(academicSkills,skill)?clone(academicSkills[skill][1]):{};
      field.value=JSON.stringify(step,null,2);
      this.applyInspector();
      this.message('已替换插件及示例参数，请核对参数和验收条件。');
    }
    insertAfterSelection() {
      const type=this.inspector.querySelector('[data-wf-insert-type]').value || 'skill';
      const reparent=this.inspector.querySelector('[data-wf-insert-reparent]').checked;
      this.flushDrafts();
      this.selected=this.model.insertAfter(this.selected,type,reparent);
      this.changed();this.render();this.view.fit([...this.model.positions.values()]);
    }
    renderInspector() {
      const selected=this.selected?this.model.step(this.selected):null;
      const picker=selected && kind(selected)==='skill'
        ? `<label>学术插件 <select data-wf-skill-picker${this.busy?' disabled':''}>${this.pluginOptions(selected.skill || '')}</select></label>` : '';
      this.inspector.innerHTML=selected?`<strong>${escape(this.selected)}</strong>${picker}
        <div class="wf-graph-insert"><label>插入类型 <select data-wf-insert-type><option value="skill">学术插件</option><option value="prompt">模型步骤</option><option value="human">人工拍板</option><option value="agent">核查 Agent</option></select></label>
        <button type="button" data-wf-insert>＋ 在此节点后插入</button>
        <label><input type="checkbox" data-wf-insert-reparent checked> 重接下游</label></div>
        <label>节点属性（JSON）<textarea aria-label="节点属性 JSON" spellcheck="false"></textarea></label>
        <button type="button" data-wf-graph-action="update">应用节点属性</button><button type="button" data-wf-graph-action="up">前移</button><button type="button" data-wf-graph-action="down">后移</button><button type="button" data-wf-graph-action="remove">移除节点</button>
        <div>上游依赖</div>${(selected.depends_on||[]).map(from=>`<button type="button" data-wf-disconnect="${escape(from)}">移除 ${escape(from)} → ${escape(this.selected)}</button>`).join('')}`:'<p>选择节点查看属性。</p>';
      const field=this.inspector.querySelector('textarea');if(field){this.inspectorBaseline=JSON.stringify(this.model.step(this.selected),null,2);field.value=this.drafts.get(this.selected)??this.inspectorBaseline;field.disabled=this.busy;}
    }
    render() {
      this.nodes.innerHTML=this.model.spec.steps.map(s=>`<article class="wf-graph-node${s.id===this.selected?' selected':''}" data-node-id="${escape(s.id)}">
        <button type="button" class="wf-graph-node-head" aria-label="选择节点 ${escape(s.id)}">${escape(s.label || s.title || s.id)}</button><div class="wf-graph-node-body">${escape(kind(s))} · ${escape(s.skill || s.agent || String(s.prompt || s.content || '').slice(0,45))}</div>
        <button type="button" class="wf-graph-port in" data-port="in" aria-label="输入端口 ${escape(s.id)}">●</button><button type="button" class="wf-graph-port out" data-port="out" aria-label="输出端口 ${escape(s.id)}">●</button></article>`).join('');
      this.nodes.querySelectorAll('.wf-graph-node').forEach(n=>{const p=this.model.positions.get(n.dataset.nodeId);n.style.transform=`translate(${p.x}px, ${p.y}px)`;});
      this.renderInspector();this.redraw();
    }
    anchor(id,port) {
      const node=[...this.nodes.querySelectorAll('.wf-graph-node')].find(n=>n.dataset.nodeId===id),button=node.querySelector('.'+port),r=button.getBoundingClientRect();
      return this.view.screenToWorld(r.left+r.width/2,r.top+r.height/2);
    }
    path(start,end,preview=false) {
      const path=document.createElementNS('http://www.w3.org/2000/svg','path'),dx=Math.max(40,Math.abs(end.x-start.x)/2);
      path.setAttribute('d',`M ${start.x} ${start.y} C ${start.x+dx} ${start.y}, ${end.x-dx} ${end.y}, ${end.x} ${end.y}`);path.setAttribute('class',preview?'preview':'dependency');path.setAttribute('marker-end','url(#'+this.arrow+')');this.svg.appendChild(path);
    }
    redraw(end=null) { this.svg.innerHTML=`<defs><marker id="${this.arrow}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" /></marker></defs>`;this.model.edges().forEach(e=>this.path(this.anchor(e.from,'out'),this.anchor(e.to,'in')));if(this.pending&&end)this.path(this.anchor(this.pending,'out'),end,true); }
    connect(to) { if(!this.pending)return;try{this.capture();const from=this.pending;this.model.connect(from,to);this.syncDependencyDraft(from,to);this.pending=null;this.changed();this.render();}catch(e){this.pending=null;this.message(e.message);this.redraw();} }
    listen(target,type,fn,options) { target.addEventListener(type,fn,options);this.listeners.push([target,type,fn]); }
    destroy() { this.listeners.forEach(([target,type,fn])=>target.removeEventListener(type,fn));this.listeners=[]; }
    bind() {
      this.listen(this.host,'focusin',async e=>{
        const picker=e.target.closest('[data-wf-skill-picker]');
        if(!picker || this.busy) return;
        await loadPluginCatalog();
        if(picker===this.inspector.querySelector('[data-wf-skill-picker]')) {
          picker.innerHTML=this.pluginOptions(this.model.step(this.selected).skill || '');
        }
      });
      this.listen(this.host,'change',e=>{
        const picker=e.target.closest('[data-wf-skill-picker]');
        if(!picker || this.busy) return;
        try { this.changePlugin(picker.value); }
        catch(error) {
          picker.value=this.model.step(this.selected).skill || '';
          this.message('未替换插件：'+error.message);
        }
      });
      this.listen(this.host,'click',e=>{
        if(this.busy)return;
        try {
          const add=e.target.closest('[data-wf-add]'),zoom=e.target.closest('[data-wf-zoom]'),port=e.target.closest('[data-port]'),head=e.target.closest('.wf-graph-node-head'),action=e.target.closest('[data-wf-graph-action]'),edge=e.target.closest('[data-wf-disconnect]');
          if(add){this.capture();const positions=[...this.model.positions.values()],last=positions.at(-1)||{x:-240,y:40};this.selected=this.model.add(add.dataset.wfAdd,last.x+280,last.y,this.useAcademicDefaults);this.changed();this.render();this.view.fit([...this.model.positions.values()]);}
          else if(zoom){const r=this.vp.getBoundingClientRect();if(zoom.dataset.wfZoom==='fit')this.view.fit([...this.model.positions.values()]);else this.view.zoom(zoom.dataset.wfZoom==='in'?1.2:1/1.2,r.left+r.width/2,r.top+r.height/2);}
          else if(port){const id=port.closest('.wf-graph-node').dataset.nodeId;if(port.dataset.port==='out'){this.pending=id;this.message('选择目标输入端口，Escape 可取消。');}else this.connect(id);}
          else if(head){this.capture();this.selected=head.closest('.wf-graph-node').dataset.nodeId;this.render();}
          else if(edge){this.capture();this.model.disconnect(edge.dataset.wfDisconnect,this.selected);this.syncDependencyDraft(edge.dataset.wfDisconnect,this.selected,true);this.changed();this.render();}
          else if(e.target.closest('[data-wf-insert]'))this.insertAfterSelection();
          else if(action){const a=action.dataset.wfGraphAction;if(a==='update'){this.applyInspector();return;}this.capture();if(a==='remove'){this.model.remove(this.selected);this.drafts.delete(this.selected);this.selected=null;}else this.model.reorder(this.selected,a==='up'?-1:1);this.changed();this.render();}
        } catch(error){this.message('未修改：'+error.message);}
      });
      this.listen(this.host,'dragstart',e=>{const add=e.target.closest('[data-wf-add]');if(add)e.dataTransfer.setData('application/x-workflow-step',add.dataset.wfAdd);});
      this.listen(this.vp,'dragover',e=>{if(!this.busy&&e.dataTransfer.types.includes('application/x-workflow-step'))e.preventDefault();});
      this.listen(this.vp,'drop',e=>{e.preventDefault();if(this.busy)return;const type=e.dataTransfer.getData('application/x-workflow-step');if(!types.includes(type))return;this.capture();const p=this.view.screenToWorld(e.clientX,e.clientY);this.selected=this.model.add(type,p.x,p.y,this.useAcademicDefaults);this.changed();this.render();});
      this.listen(this.vp,'wheel',e=>{e.preventDefault();if(e.ctrlKey||e.metaKey)this.view.zoom(e.deltaY<0?1.1:1/1.1,e.clientX,e.clientY);else this.view.pan(-e.deltaX,-e.deltaY);},{passive:false});
      this.listen(this.vp,'keydown',e=>{if(e.key==='Escape'){this.pending=null;this.redraw();this.message('已取消连线。');}});
      this.listen(this.vp,'pointerdown',e=>{
        if(this.busy||e.button!==0)return;
        const port=e.target.closest('[data-port]'),head=e.target.closest('.wf-graph-node-head');
        if(port&&port.dataset.port==='out'){
          this.pending=port.closest('.wf-graph-node').dataset.nodeId;this.message('选择目标输入端口，Escape 可取消。');
          const move=ev=>this.redraw(this.view.screenToWorld(ev.clientX,ev.clientY));
          const up=ev=>{this.vp.removeEventListener('pointermove',move);this.vp.removeEventListener('pointerup',up);this.vp.removeEventListener('pointercancel',cancel);const target=document.elementFromPoint(ev.clientX,ev.clientY)?.closest('[data-port]');if(target?.dataset.port==='in')this.connect(target.closest('.wf-graph-node').dataset.nodeId);else this.redraw();};
          const cancel=()=>{this.pending=null;this.vp.removeEventListener('pointermove',move);this.vp.removeEventListener('pointerup',up);this.vp.removeEventListener('pointercancel',cancel);this.redraw();};
          this.vp.setPointerCapture(e.pointerId);this.vp.addEventListener('pointermove',move);this.vp.addEventListener('pointerup',up);this.vp.addEventListener('pointercancel',cancel);return;
        }
        if(port||(!head&&e.target.closest('.wf-graph-node')))return;
        const id=head?.closest('.wf-graph-node').dataset.nodeId,start=this.view.screenToWorld(e.clientX,e.clientY),origin=id?{...this.model.positions.get(id)}:null;
        if(id){this.capture();this.selected=id;this.renderInspector();this.nodes.querySelectorAll('.wf-graph-node').forEach(n=>{if(n.dataset.nodeId===id)n.classList.add('selected');else n.classList.remove('selected');});}
        let last={x:e.clientX,y:e.clientY},moved=false;
        this.vp.setPointerCapture(e.pointerId);
        const move=ev=>{if(id){const p=this.view.screenToWorld(ev.clientX,ev.clientY);this.model.move(id,origin.x+p.x-start.x,origin.y+p.y-start.y,!ev.altKey);const position=this.model.positions.get(id);head.closest('.wf-graph-node').style.transform=`translate(${position.x}px, ${position.y}px)`;this.redraw();}else this.view.pan(ev.clientX-last.x,ev.clientY-last.y);last={x:ev.clientX,y:ev.clientY};moved=true;};
        const up=()=>{this.vp.removeEventListener('pointermove',move);this.vp.removeEventListener('pointerup',up);this.vp.removeEventListener('pointercancel',up);if(id&&moved)this.changed();};
        this.vp.addEventListener('pointermove',move);this.vp.addEventListener('pointerup',up);this.vp.addEventListener('pointercancel',up);
      });
    }
  }
  window.WorkflowGraph={Model,Viewport,Editor,checkGraph};
})();
