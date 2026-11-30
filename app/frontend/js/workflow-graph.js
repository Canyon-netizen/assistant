/* 真实 steps/depends_on 的可视化编辑；执行仍由工作流引擎负责。 */
(function () {
  'use strict';
  const clone = x => JSON.parse(JSON.stringify(x));
  const object = x => x && typeof x === 'object' && !Array.isArray(x);
  const types = ['skill', 'prompt', 'human', 'agent'];
  const deferredVisualFields = new Set(['id','approval_timeout_seconds']);
  const visualFieldKey = field => field.dataset.wfParamKey===undefined ? field.dataset.wfVfield : 'param:'+field.dataset.wfParamKey;
  const visualFields = '[data-wf-vfield],[data-wf-param-key]';
  const badges = {skill:'🧪 技能', prompt:'✨ 模型', human:'🛑 人工拍板', agent:'🤖 代理', bridge:'📤 投递'};
  const runBadges = {
    pending:'⏳ 等待', running:'⚡ 运行中', ok:'✅ 完成', warn:'⚠️ 需核对',
    failed:'❌ 失败', skipped:'⏭ 跳过', waiting:'🛑 等待拍板',
  };
  const completedStates = new Set(['ok', 'warn']);
  const approvalButtons = `<div class="wf-graph-run-actions" hidden>
    <button type="button" data-wf-canvas-decision="approve">✅ 批准并继续</button>
    <button type="button" data-wf-canvas-decision="reject">✋ 拒绝并中止</button>
  </div>`;
  function pendingApproval(run) {
    const gate=run?.approval;
    return ['pending','running','waiting'].includes(run?.status) && !run.stop_requested
      && gate?.step_id && gate.request_id && [undefined,null,'pending','waiting'].includes(gate.state) ? gate : null;
  }
  function approvalEvidence(gate) {
    const preview=gate?.preview;
    if (preview==null) return {readable:false,text:'⚠️ 缺少拍板证据，无法批准。'};
    const readable=Boolean(object(preview) && !preview.blocked && !preview.blocked_reason && !preview.error
      && !preview.unavailable && preview.available!==false
      && ['recorded','partial'].includes(preview.state) && Object.hasOwn(preview,'value') && preview.value!==undefined);
    if (!readable) {
      const reason=preview?.blocked_reason || preview?.error || preview?.reason;
      return {readable,text:'⚠️ 拍板证据不可用，无法批准。'+(typeof reason==='string' ? ' '+reason : '')};
    }
    const reasons=Array.isArray(preview.reasons) ? preview.reasons : [];
    const text=[preview.state==='partial' ? '部分预览' : '',...reasons,JSON.stringify(preview.value,null,2)].filter(Boolean).join('\n');
    return {readable,text};
  }
  function formatStepElapsed(ms) {
    return ms<1000 ? ms+' ms' : (ms/1000).toFixed(1)+' 秒';
  }
  const nodeWidth = 224, nodeHeight = 124;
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
  const kind = step => step.type || (Object.hasOwn(step,'skill') ? 'skill' : Object.hasOwn(step,'prompt') ? 'prompt' : 'human');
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
  function reachable(id, neighbors) {
    const visited=new Set(), stack=[id];
    while (stack.length) {
      const next=stack.pop();
      if (visited.has(next)) continue;
      visited.add(next);
      stack.push(...neighbors(next));
    }
    return visited;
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
      const deps=step.depends_on ?? [];
      if(!Array.isArray(deps) || deps.some(d=>!ids.has(d)) || new Set(deps).size!==deps.length) throw new Error('依赖须存在且不能重复');
      visiting.add(step.id);
      const depth=Math.max(-1,...deps.map(id=>visit(byId.get(id))))+1;
      visiting.delete(step.id); depths.set(step.id,depth);
      return depth;
    }
    steps.forEach(visit);
    return depths;
  }
  function layeredPositions(steps, depths) {
    const adjacent=new Map(steps.map(({id})=>[id,[]]));
    for (const {id,depends_on} of steps) for (const from of depends_on || []) {
      adjacent.get(id).push(from);
      adjacent.get(from).push(id);
    }
    const positions=new Map();
    let baseY=60;
    for (const {id} of steps) {
      if (positions.has(id)) continue;
      const component=reachable(id,node=>adjacent.get(node)), layers=new Map();
      for (const step of steps) {
        if (!component.has(step.id)) continue;
        const depth=depths.get(step.id);
        if (!layers.has(depth)) layers.set(depth, []);
        layers.get(depth).push(step.id);
      }
      const rows=Math.max(...[...layers.values()].map(ids=>ids.length));
      for (const [depth,ids] of layers) ids.forEach((node,row)=>{
        positions.set(node,{x:60+depth*300,y:baseY+(row+(rows-ids.length)/2)*150});
      });
      baseY+=rows*150;
    }
    return positions;
  }

  function parseDraft(raw, id) {
    try { return JSON.parse(raw); }
    catch { throw new SyntaxError(`节点 ${id} 的高级 JSON 存在语法错误，请先修复`); }
  }
  function sameDependencies(before, after) {
    const left=before.depends_on || [], right=after.depends_on || [];
    return left.length===right.length && left.every(id=>right.includes(id));
  }

  function typeOptions(current) {
    return (current === 'bridge' ? [...types, current] : types).map(type =>
      `<option value="${type}"${type === current ? ' selected' : ''}>${badges[type]}</option>`
    ).join('');
  }
  function paramText(value) {
    return typeof value === 'string' ? value : JSON.stringify(value);
  }
  function paramValue(text, previous) {
    if (typeof previous === 'string') return text;
    try {
      return JSON.parse(text, (_, item) => {
        if (typeof item === 'number' && !Number.isFinite(item)) throw new Error('参数必须为有限数值');
        return item;
      });
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      return text;
    }
  }

  class Model {
    constructor(spec) {
      this.spec=clone(spec); this.spec.steps=this.spec.steps || this.spec.nodes;
      const depths=checkGraph(this.spec.steps);
      if(this.spec.editor!==undefined && !object(this.spec.editor)) throw new Error('editor 字段须为对象；请在 YAML 中调整');
      if(this.spec.editor?.layout!==undefined && !object(this.spec.editor.layout)) throw new Error('editor.layout 字段须为对象；请在 YAML 中调整');
      this.positions=layeredPositions(this.spec.steps,depths); this.version=0;
      const layout=this.spec.editor?.layout || {};
      for (const id of this.positions.keys()) {
        const p = Object.hasOwn(layout,id) ? layout[id] : null;
        if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) this.positions.set(id,{x:p.x,y:p.y});
      }
    }
    step(id) { const s=this.spec.steps.find(s=>s.id===id); if(!s) throw new Error('节点不存在'); return s; }
    edges() { return this.spec.steps.flatMap(s=>(s.depends_on || []).map(from=>({from,to:s.id}))); }
    autoLayout() {
      this.positions = layeredPositions(this.spec.steps,checkGraph(this.spec.steps));
      this.version++;
      return this.positions;
    }
    connectionOptions(id, upstream = false) {
      const adjacent = new Map(this.spec.steps.map(step => [step.id, []]));
      for (const {from,to} of this.edges()) adjacent.get(upstream ? from : to).push(upstream ? to : from);
      const blocked = reachable(id,node=>adjacent.get(node));
      const connected = new Set(upstream ? this.step(id).depends_on : this.spec.steps
        .filter(step => step.depends_on?.includes(id)).map(step => step.id));
      return this.spec.steps.filter(step => !blocked.has(step.id) && !connected.has(step.id));
    }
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
      const {x,y}=this.positions.get(stepId), nextX=x+300;
      const positions=[...this.positions.values()];
      const occupied=row=>positions.some(p=>Math.abs(p.x-nextX)<nodeWidth && Math.abs(p.y-row)<nodeHeight);
      let nextY=y;
      for(let iter=0;iter<200 && occupied(nextY);iter++) {
        const shifted=nextY+150;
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
      if (!object(candidate)) throw new Error('节点属性须为 JSON 对象');
      const steps=clone(this.spec.steps), index=steps.findIndex(s=>s.id===id);
      if(index<0) throw new Error('节点不存在');
      steps[index]=clone(candidate);
      if(candidate.id!==id) steps.forEach(s=>{if(Array.isArray(s.depends_on))s.depends_on=s.depends_on.map(d=>d===id?candidate.id:d);});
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
  function graphBounds(positions) {
    const left = Math.min(...positions.map(p => p.x));
    const top = Math.min(...positions.map(p => p.y));
    const width = Math.max(...positions.map(p => p.x + nodeWidth)) - left;
    const height = Math.max(...positions.map(p => p.y + nodeHeight)) - top;
    return {left, top, width, height};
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
    resetIfHidden(r) {
      if (!Number.isFinite(r.width) || !Number.isFinite(r.height) || r.width < 80 || r.height < 80) {
        this.scale = 0.85;
        this.tx = 28;
        this.ty = 36;
        this.apply();
        return true;
      }
      return false;
    }
    fit(positions) {
      if (!positions.length) return;
      const r = this.viewport.getBoundingClientRect();
      if (this.resetIfHidden(r)) return;
      const {left, top, width, height} = graphBounds(positions);
      this.scale = Math.max(0.25, Math.min(1, (r.width - 60) / width, (r.height - 60) / height));
      this.tx = (r.width - width * this.scale) / 2 - left * this.scale;
      this.ty = (r.height - height * this.scale) / 2 - top * this.scale;
      this.apply();
    }
    focusInitial(positions) {
      if (!positions.length) return;
      const r = this.viewport.getBoundingClientRect();
      if (this.resetIfHidden(r)) return;
      const {left, top, width, height} = graphBounds(positions);
      const verticalScale = (r.height - 60) / height;
      const naturalScale = Math.min(1, (r.width - 60) / width, verticalScale);
      if (naturalScale >= 0.72) {
        this.scale = naturalScale;
        this.tx = (r.width - width * this.scale) / 2 - left * this.scale;
        this.ty = Math.max(24, (r.height - height * this.scale) * 0.36) - top * this.scale;
      } else {
        this.scale = Math.min(0.84, Math.max(0.75, verticalScale));
        this.tx = 28 - left * this.scale;
        this.ty = Math.max(24, (r.height - height * this.scale) * 0.34) - top * this.scale;
      }
      this.apply();
    }
  }
  class Editor {
    constructor(host,spec,onChange=()=>{}) {
      this.host=host;this.model=new Model(spec);this.onChange=onChange;this.pending=null;this.drafts=new Map();this.busy=false;this.listeners=[];
      this.selected = this.model.spec.steps[0]?.id ?? null;
      this.invalidFields=new Map();
      this.runSteps=new Map();
      this.edgePaths=[];
      this.lockedControls=new WeakSet();this.paramEdits=new WeakMap();
      this.useAcademicDefaults=!this.model.spec.steps.every(step=>step.skill==='unit_convert');
      this.arrow='wf-arrow-'+Math.random().toString(36).slice(2);
      host.innerHTML=`<div class="wf-graph-tools">${types.map(t=>`<button type="button" draggable="true" data-wf-add="${t}">＋ ${t==='skill'?'技能':t==='prompt'?'模型步骤':t==='human'?'人工确认':'核查 Agent'}</button>`).join('')}
        <button type="button" data-wf-zoom="out" aria-label="缩小画布">−</button><span class="wf-graph-scale">100%</span>
        <button type="button" data-wf-zoom="in" aria-label="放大画布">＋</button><button type="button" data-wf-zoom="fit">适应画布</button>
        <button type="button" data-wf-auto-layout>✨ 自动排布</button></div>
        <p class="wf-editor-hint">拖动卡片移动节点。从右侧端口拖到左侧端口建立依赖，也可以依次点击端口。用右侧属性面板将上游结果绑定到参数或提示词。</p>
        <div class="wf-graph-grid"><div class="wf-graph-viewport" tabindex="0" aria-label="工作流画布"><div class="wf-graph-world"><svg class="wf-graph-edges" aria-hidden="true"></svg><div class="wf-graph-nodes"></div><div class="wf-graph-edge-controls"></div></div></div>
        <aside class="wf-graph-inspector" aria-label="节点属性"></aside></div><p class="wf-graph-message" role="status">画布编辑不会执行节点。</p>`;
      this.vp=host.querySelector('.wf-graph-viewport');this.world=host.querySelector('.wf-graph-world');this.nodes=host.querySelector('.wf-graph-nodes');this.svg=host.querySelector('.wf-graph-edges');this.inspector=host.querySelector('.wf-graph-inspector');
      this.edgeControls=host.querySelector('.wf-graph-edge-controls');
      this.view=new Viewport(this.vp,this.world,s=>{host.querySelector('.wf-graph-scale').textContent=Math.round(s*100)+'%';});
      this.bind();
      this.render();
      this.view.focusInitial([...this.model.positions.values()]);
    }
    message(text) { this.host.querySelector('.wf-graph-message').textContent=text; }
    setRunState(snapshot, handlers={}) {
      if (!snapshot || snapshot.run_id!==this.runSnapshot?.run_id) {
        this.clearOutputPreview();
        this.selectedApproval=null;
      }
      this.runSnapshot=snapshot;
      this.runHandlers=handlers;
      this.runSteps=new Map((snapshot?.steps || []).map(step=>[step.id,step]));
      this.approval=pendingApproval(snapshot);
      this.renderNodeStates();
      this.renderEdgeStates();
      const approval=this.approval;
      if (approval && this.selectedApproval!==approval.request_id && this.nodeElements.has(approval.step_id)
          && !this.gesture && !this.busy && !this.inspector.contains?.(document.activeElement)
          && !this.hasDrafts() && !this.hasPendingParam()) {
        this.selectedApproval=approval.request_id;
        this.selectNode(approval.step_id);
        this.inspector.scrollTop=0;
        this.revealNode(approval.step_id);
      }
      this.renderRunInspector();
    }
    revealNode(id) {
      const {x,y}=this.model.positions.get(id), {scale,tx,ty}=this.view;
      const {width,height}=this.vp.getBoundingClientRect();
      if (width<80 || height<80) return;
      const left=x*scale+tx, top=y*scale+ty;
      if (left<8 || top<8 || left+nodeWidth*scale>width-8 || top+nodeHeight*scale>height-8) {
        this.view.pan((width-nodeWidth*scale)/2-left,(height-nodeHeight*scale)/2-top);
      }
    }
    stepState(id) {
      if (!this.runSnapshot) return '';
      if (this.approval?.step_id===id) return 'waiting';
      const step=this.runSteps.get(id);
      const status=step?.status;
      if (status==='unverified' || (status==='ok' && window.WorkflowClient?.stepLineBlock(step).cls==='warn')) return 'warn';
      return Object.hasOwn(runBadges,status) ? status : 'pending';
    }
    updateApprovalButtons(host,id) {
      const {approvalLocked,allowApproval}=this.runHandlers || {};
      const visible=this.approval?.step_id===id;
      host.hidden=!visible;
      if (!visible) return;
      const [approve,reject]=host.querySelectorAll('[data-wf-canvas-decision]');
      approve.disabled=Boolean(this.busy || approvalLocked || !allowApproval);
      reject.disabled=Boolean(this.busy || approvalLocked);
    }
    renderNodeStates() {
      for (const [id,node] of this.nodeElements) {
        const state=this.stepState(id), previous=node.dataset.runState;
        if (previous!==state) {
          if (previous) node.classList.remove('run-'+previous);
          if (state) node.classList.add('run-'+state);
          node.dataset.runState=state;
        }
        const badge=node.querySelector('.wf-graph-run-badge');
        const elapsed=this.runSteps.get(id)?.elapsed_ms;
        const label=state==='ok' && Number.isFinite(elapsed) ? '✅ '+formatStepElapsed(elapsed) : runBadges[state] || '';
        badge.hidden=!state;
        if (badge.textContent!==label) badge.textContent=label;
        this.updateApprovalButtons(node.querySelector('.wf-graph-run-actions'),id);
      }
    }
    renderEdgeStates() {
      for (const {from,to,path} of this.edgePaths) {
        const target=this.stepState(to), advanced=completedStates.has(this.stepState(from));
        const status=advanced && ['running','waiting'].includes(target) ? ' edge-active'
          : advanced && (completedStates.has(target) || target==='failed') ? ' edge-done' : '';
        if (path.getAttribute?.('class')!== 'dependency'+status) path.setAttribute('class','dependency'+status);
      }
    }
    renderRunInspector() {
      const live=this.inspector.querySelector('.wf-graph-live');
      const run=this.runSnapshot, id=this.selected;
      if (!live) return;
      live.hidden=!run;
      if (!run) return;
      const step=this.runSteps.get(id);
      const {approvalNote}=this.runHandlers;
      const gate=this.approval?.step_id===id ? this.approval : null;
      const state=this.stepState(id);
      const line=step && window.WorkflowClient?.stepLineBlock(step);
      const duration=Number.isFinite(step?.elapsed_ms) && (step.elapsed_ms>0 || !['pending','running','waiting'].includes(state))
        ? formatStepElapsed(step.elapsed_ms) : '';
      const setText=(selector,value)=>{
        const field=live.querySelector(selector);
        if (field.textContent!==value) field.textContent=value;
        field.hidden=!value;
      };
      setText('.wf-graph-live-status', runBadges[state]+(duration ? ' · '+duration : ''));
      setText('.wf-graph-live-reason', line?.text || '');
      const decision=step?.human_decision;
      setText('.wf-graph-live-decision', approvalNote?.stepId===id ? approvalNote.text
        : decision && window.WorkflowClient ? window.WorkflowClient.humanDecisionText(step) : '');
      setText('.wf-graph-live-evidence',gate ? approvalEvidence(gate).text : '');
      this.updateApprovalButtons(live.querySelector('.wf-graph-run-actions'),id);
      const path=step?.output_path;
      if (this.outputPreview && (this.outputPreview.id!==id || this.outputPreview.path!==path)) this.clearOutputPreview();
      const button=live.querySelector('[data-wf-canvas-output]');
      button.hidden=!path || !this.runHandlers.readOutput;
      button.disabled=Boolean(this.busy || this.outputPreview?.loading);
      setText('.wf-graph-live-output',this.outputPreview?.text || '');
    }
    clearOutputPreview() {
      this.outputPreview?.controller?.abort();
      this.outputPreview=null;
    }
    async previewOutput() {
      const id=this.selected, path=this.runSteps.get(id)?.output_path;
      if (!path || !this.runHandlers.readOutput || this.outputPreview?.loading) return;
      if (this.outputPreview?.loaded) {
        this.clearOutputPreview();
        this.renderRunInspector();
        return;
      }
      const controller=typeof AbortController==='function' ? new AbortController() : null;
      const preview={id,path,controller,loading:true,text:'正在读取本步产出…'};
      this.outputPreview=preview;
      this.renderRunInspector();
      try {
        preview.text=(await this.runHandlers.readOutput(path,controller?.signal)) || '（产出是空文件）';
        preview.loaded=true;
      } catch (error) {
        preview.text='读不出来：'+error.message;
      } finally {
        preview.loading=false;
        if (this.outputPreview===preview) this.renderRunInspector();
      }
    }
    setInspectorDisabled(disabled) {
      for (const field of this.inspector.querySelectorAll('input,select,textarea,button')) {
        if (disabled && !field.disabled) {
          this.lockedControls.add(field);
          field.disabled=true;
        } else if (!disabled && this.lockedControls.delete(field)) field.disabled=false;
      }
      if (!disabled && this.runSnapshot) {
        this.renderNodeStates();
        this.renderRunInspector();
      }
    }
    hasDrafts() {
      const field=this.inspector.querySelector('textarea');
      return Boolean(this.invalidFields.size || this.pendingVisualField() ||
        (field && field.value!==this.inspectorBaseline) || [...this.drafts.keys()].some(id=>id!==this.selected));
    }
    pendingVisualField() {
      if (!this.selected) return;
      const step=this.model.step(this.selected);
      return [...this.inspector.querySelectorAll('[data-wf-vfield]')].some(field=>this.hasPendingVisualValue(field,step));
    }
    hasPendingVisualValue(field,step) {
      const key=field.dataset.wfVfield;
      if (key==='id') return field.value.trim()!==step.id;
      if (key==='approval_timeout_seconds') return field.validity?.badInput || field.value!==String(step[key] ?? '');
      return false;
    }
    hasPendingParam() {
      return this.inspector.querySelector('[data-wf-param-name]')?.value ||
        this.inspector.querySelector('[data-wf-param-value]')?.value;
    }
    markVisualField(field, error) {
      const id=this.selected, key=visualFieldKey(field);
      if (error) {
        if (!this.invalidFields.has(id)) this.invalidFields.set(id,new Map());
        this.invalidFields.get(id).set(key,{value:field.value,message:error.message});
        const current=[...this.inspector.querySelectorAll(visualFields)].find(input=>visualFieldKey(input)===key);
        if (current && current!==field) {
          current.value=field.value;
          current.setAttribute('aria-invalid','true');
        }
      } else {
        const fields=this.invalidFields.get(id);
        fields?.delete(key);
        if (!fields?.size) this.invalidFields.delete(id);
      }
      field.setAttribute('aria-invalid',String(Boolean(error)));
    }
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
    syncRenameDrafts(old,id,drafts=this.drafts) {
      if(old===id)return;
      for(const [key,raw] of drafts) {
        try { const step=rename(JSON.parse(raw),old,id);if(Array.isArray(step?.depends_on))step.depends_on=step.depends_on.map(d=>d===old?id:d);drafts.set(key,JSON.stringify(step,null,2)); }
        catch { /* 尚未完成的 JSON 不重写，保存入口会保留并报告。 */ }
      }
    }
    flushDrafts() {
      this.capture();
      for (const [id,fields] of this.invalidFields) {
        const {message}=fields.values().next().value;
        throw new Error(`节点 ${id} 有待修正的属性：${message}`);
      }
      if (this.pendingVisualField()) throw new Error(`请先确认节点 ${this.selected} 的属性编辑`);
      if (!this.drafts.size) return;
      const staging=new Model(this.model.spec), drafts=new Map(this.drafts);
      staging.positions=new Map(this.model.positions);
      staging.version=this.model.version;
      let selected=this.selected, pending=this.pending, topologyChanged=false;
      for (const id of drafts.keys()) {
        const before=staging.step(id), candidate=parseDraft(drafts.get(id),id);
        drafts.delete(id);
        if (JSON.stringify(candidate)===JSON.stringify(before)) continue;
        const next=staging.update(id,candidate);
        topologyChanged ||= id!==next || !sameDependencies(before,candidate);
        if (selected===id) selected=next;
        if (pending===id) pending=next;
        this.syncRenameDrafts(id,next,drafts);
      }
      if (staging.version!==this.model.version) {
        Object.assign(this.model,staging);
        this.selected=selected;this.pending=pending;
        this.changed();
      }
      this.drafts.clear();
      if (topologyChanged) this.render();
      else {
        for (const step of this.model.spec.steps) this.updateNodePreview(step);
        this.renderInspector();
      }
    }
    applyInspector() {
      const field=this.inspector.querySelector('textarea');
      if (!field || field.value===this.inspectorBaseline) return;
      this.capture();
      this.updateSelected(parseDraft(field.value,this.selected),true);
    }
    updateSelected(candidate, refreshInspector) {
      const old=this.selected, before=this.model.step(old);
      const changed=JSON.stringify(before)!==JSON.stringify(candidate);
      if (changed) this.selected=this.model.update(old,candidate);
      const invalid=this.invalidFields.get(old);
      if (invalid) {
        if (kind(candidate)!=='human') invalid.delete('approval_timeout_seconds');
        for (const key of invalid.keys()) {
          if (key.startsWith('param:') && (kind(candidate)!=='skill' || !Object.hasOwn(candidate.params || {},key.slice(6))))
            invalid.delete(key);
        }
        this.invalidFields.delete(old);
        if (invalid.size) this.invalidFields.set(this.selected,invalid);
      }
      this.drafts.delete(old);
      this.syncRenameDrafts(old,this.selected);
      if (this.pending===old) this.pending=this.selected;
      if (changed) this.changed();
      if (old!==this.selected || !sameDependencies(before,candidate)) this.render();
      else {
        if (changed) this.updateNodePreview(candidate);
        if (refreshInspector) this.renderInspector();
        else if (changed) {
          this.inspectorBaseline=JSON.stringify(candidate,null,2);
          this.inspector.querySelector('textarea').value=this.inspectorBaseline;
        }
      }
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
      const replaced=this.editVisual(step=>{
        if (kind(step)!=='skill' || skill===step.skill) return;
        step.type='skill';step.skill=skill;
        step.params=Object.hasOwn(academicSkills,skill)?clone(academicSkills[skill][1]):{};
        return true;
      });
      if (replaced) this.message('已替换插件及示例参数，请核对参数和验收条件。');
    }
    insertAfterSelection() {
      const type=this.inspector.querySelector('[data-wf-insert-type]').value || 'skill';
      const reparent=this.inspector.querySelector('[data-wf-insert-reparent]').checked;
      this.flushDrafts();
      this.selected=this.model.insertAfter(this.selected,type,reparent);
      this.changed();this.render();this.view.fit([...this.model.positions.values()]);
    }
    bindings(step) {
      return [
        ...(step.depends_on || []).map(id => '${steps.' + id + '.result}'),
        ...Object.keys(this.model.spec.params || {}).map(name => '${' + name + '}'),
      ];
    }
    renderContent(step) {
      const type = kind(step), bindings = this.bindings(step);
      if (type === 'skill') {
        const options = '<option value="">绑定输入</option>' + bindings.map(binding =>
          `<option value="${escape(binding)}">${escape(binding)}</option>`).join('');
        return `<label>学术插件 <select data-wf-skill-picker>${this.pluginOptions(step.skill || '')}</select></label>
          <div class="wf-graph-param-list"><strong>参数映射</strong>
          ${Object.entries(step.params || {}).map(([key,value]) => `<div class="wf-graph-param">
            <label>${escape(key)}<input data-wf-param-key="${escape(key)}" value="${escape(paramText(value))}" spellcheck="false"></label>
            <select data-wf-param-binding="${escape(key)}" aria-label="绑定参数 ${escape(key)}"${bindings.length?'':' disabled'}>${options}</select>
            <button type="button" data-wf-param-remove="${escape(key)}" aria-label="删除参数 ${escape(key)}">×</button>
          </div>`).join('')}
          <div class="wf-graph-param-add">
            <input data-wf-param-name aria-label="新参数名称" placeholder="参数名" spellcheck="false">
            <input data-wf-param-value aria-label="新参数值" placeholder="参数值">
            <button type="button" data-wf-param-add>＋ 新增参数</button>
          </div></div>`;
      }
      if (type === 'bridge') return '';
      const agent = type === 'agent', human = type === 'human';
      return `${agent ? `<label>代理名<input data-wf-vfield="agent" value="${escape(step.agent)}"></label>` : ''}
        <label>${agent?'任务指令':human?'审批说明':'提示词'}<textarea data-wf-vfield="${agent?'task':'prompt'}" rows="${agent?4:5}"></textarea></label>
        ${human ? `<label>超时秒数<input type="number" min="1" max="86400" step="1" placeholder="1800" data-wf-vfield="approval_timeout_seconds" value="${escape(step.approval_timeout_seconds)}"></label>` : ''}
        ${bindings.length ? `<div><p class="wf-editor-hint">点击插入上游流向内容或工作流参数</p><div class="wf-graph-chips">
          ${bindings.map(binding => `<button type="button" data-wf-insert-var="${escape(binding)}">＋ ${escape(binding)}</button>`).join('')}
        </div></div>` : ''}`;
    }
    renderFlowOptions(id, upstream) {
      const candidates = this.model.connectionOptions(id,upstream);
      const placeholder = candidates.length ? (upstream ? '连接上游节点…' : '连接下游节点…') : '无可连接节点';
      return `<select data-wf-add-${upstream?'upstream':'downstream'} aria-label="${upstream?'连接上游节点':'连接下游节点'}"${candidates.length?'':' disabled'}>
        <option value="">${placeholder}</option>${candidates.map(step => `<option value="${escape(step.id)}">${escape(step.label ? step.label + ' · ' + step.id : step.id)}</option>`).join('')}
      </select>`;
    }
    renderInspector() {
      if (!this.selected) {
        this.clearOutputPreview();
        this.inspector.innerHTML='<strong>节点属性</strong><p class="wf-editor-hint">选择画布上的卡片，编辑节点内容和数据流向。</p>';
        return;
      }
      const step=this.model.step(this.selected), id=escape(step.id);
      const advancedOpen=this.inspector.querySelector('.wf-graph-advanced-json')?.open;
      const insertType=this.inspector.querySelector('[data-wf-insert-type]')?.value || 'skill';
      const reparent=this.inspector.querySelector('[data-wf-insert-reparent]')?.checked ?? true;
      const downstream=this.model.spec.steps.filter(node=>node.depends_on?.includes(step.id));
      this.inspector.innerHTML=`<details class="wf-graph-advanced-json"${advancedOpen?' open':''}>
          <summary>高级 JSON（同步）</summary><textarea data-wf-json-editor aria-label="节点属性 JSON" spellcheck="false"></textarea>
        </details>
        <section class="wf-graph-properties">
          <strong>节点属性</strong>
          <label>节点 ID<input data-wf-vfield="id" value="${id}" spellcheck="false"></label>
          <label>显示名称<input data-wf-vfield="label" value="${escape(step.label)}" placeholder="${escape(step.title || step.id)}"></label>
          <label>节点类型<select data-wf-vfield="type">${typeOptions(kind(step))}</select></label>
          ${this.renderContent(step)}
        </section>
        <section class="wf-graph-live" hidden>
          <strong>📡 本步执行实况</strong>
          <div class="wf-graph-live-status"></div>
          <div class="wf-graph-live-reason"></div>
          <pre class="wf-graph-live-evidence" hidden></pre>
          ${approvalButtons}
          <div class="wf-graph-live-decision" hidden></div>
          <button type="button" data-wf-canvas-output hidden>📄 查看本步产出</button>
          <pre class="wf-graph-live-output" role="status" hidden></pre>
        </section>
        <section class="wf-graph-flow">
          <strong>⬅️ 上游输入</strong>
          <div class="wf-graph-chips">${(step.depends_on||[]).map(from=>`<button type="button" data-wf-disconnect="${escape(from)}" title="断开 ${escape(from)} → ${id}">${escape(from)} ×</button>`).join('')}</div>
          ${this.renderFlowOptions(step.id,true)}
          <strong>➡️ 下游输出</strong>
          <div class="wf-graph-chips">${downstream.map(node=>`<button type="button" data-wf-disconnect-down="${escape(node.id)}" title="断开 ${id} → ${escape(node.id)}">${escape(node.id)} ×</button>`).join('')}</div>
          ${this.renderFlowOptions(step.id,false)}
          <div class="wf-graph-insert"><label>插入类型<select data-wf-insert-type>${typeOptions(insertType)}</select></label>
            <label><input type="checkbox" data-wf-insert-reparent${reparent?' checked':''}> 重接下游</label>
            <button type="button" data-wf-insert>＋ 在此节点后插入</button>
          </div>
        </section>
        <div class="wf-graph-inspector-actions">
          <button type="button" data-wf-graph-action="update">应用更改</button>
          <button type="button" data-wf-graph-action="up">前移</button><button type="button" data-wf-graph-action="down">后移</button>
          <button type="button" data-wf-graph-action="remove">移除节点</button>
        </div>`;
      const field=this.inspector.querySelector('textarea');
      this.inspectorBaseline=JSON.stringify(step,null,2);
      field.value=this.drafts.get(this.selected)??this.inspectorBaseline;
      const content=this.inspector.querySelectorAll('textarea')[1];
      if (content) content.value=content.dataset.wfVfield==='task' ? step.task ?? '' : step.prompt ?? step.content ?? '';
      const invalid=this.invalidFields.get(this.selected);
      for (const input of this.inspector.querySelectorAll(visualFields)) {
        const draft=invalid?.get(visualFieldKey(input));
        if (draft) {
          input.value=draft.value;
          input.setAttribute('aria-invalid','true');
        }
      }
      this.renderRunInspector();
      if (this.busy) this.setInspectorDisabled(true);
    }
    editVisual(edit, refreshInspector = true) {
      this.applyInspector();
      const step=clone(this.model.step(this.selected));
      const result=edit(step);
      this.updateSelected(step,refreshInspector);
      return result;
    }
    changeVisualField(field) {
      const key=field.dataset.wfVfield, value=field.value;
      let current;
      this.editVisual(step=>{
        current=[...this.inspector.querySelectorAll('[data-wf-vfield]')].find(input=>input.dataset.wfVfield===key);
        if (!current) throw new Error('高级 JSON 已更新节点类型，请使用当前属性控件');
        if (key === 'type') {
          if (value === kind(step) || !types.includes(value)) return;
          step.type=value;
          if (value !== 'human') {
            delete step.approval_timeout_seconds;
            delete step.approval_requirements;
          }
          if (value === 'skill' && !step.skill) {
            step.skill='arxiv_search';
            step.params ??= clone(academicSkills.arxiv_search[1]);
          } else if (value === 'agent') {
            step.agent ||= 'fact_checker';
            step.task ??= '核对上游结论中的引用。';
          } else if (value === 'prompt' || value === 'human') {
            step.prompt ||= step.content || (value === 'human' ? '请核对上一步的证据后确认。' : '请根据已有证据撰写研究摘要。');
          }
        } else if (key === 'approval_timeout_seconds') {
          if (field.validity?.badInput) throw new Error('超时秒数须为 1 至 86400 的整数');
          if (value === '') delete step[key];
          else {
            const seconds=Number(value);
            if (!Number.isInteger(seconds) || seconds<1 || seconds>86400) throw new Error('超时秒数须为 1 至 86400 的整数');
            step[key]=seconds;
          }
        } else {
          step[key]=key==='id' ? value.trim() : value;
        }
      },key==='type');
      if (deferredVisualFields.has(key)) {
        const actual=[...this.inspector.querySelectorAll('[data-wf-vfield]')].find(input=>input.dataset.wfVfield===key);
        if (actual) {
          this.markVisualField(actual);
          actual.value=String(this.model.step(this.selected)[key] ?? '');
        }
      } else if (current!==field && key!=='type') current.value=value;
    }
    insertVariable(binding) {
      this.applyInspector();
      const field=this.inspector.querySelectorAll('textarea')[1];
      const step=clone(this.model.step(this.selected));
      if (!field || !this.bindings(step).includes(binding)) throw new Error('该变量已不可用，请从当前属性面板选择');
      const start=field.selectionStart ?? field.value.length, end=field.selectionEnd ?? start;
      const value=field.value.slice(0,start)+binding+field.value.slice(end);
      step[field.dataset.wfVfield]=value;
      this.updateSelected(step,false);
      field.value=value;
      field.focus?.({preventScroll:true});
      field.setSelectionRange?.(start+binding.length,start+binding.length);
    }
    changeParam(source, committed) {
      const {wfParamKey,wfParamBinding}=source.dataset, value=source.value;
      const key=wfParamKey ?? wfParamBinding, binding=wfParamBinding!==undefined;
      let field;
      this.editVisual(step=>{
        field=[...this.inspector.querySelectorAll('[data-wf-param-key]')].find(input=>input.dataset.wfParamKey===key);
        if (!field) throw new Error('该参数已不可用，请从当前属性面板选择');
        if (binding && !this.bindings(step).includes(value)) throw new Error('该变量已不可用，请从当前属性面板选择');
        if (!this.paramEdits.has(field)) this.paramEdits.set(field,step.params[key]);
        // 连续输入可能暂时无法解析，按本次编辑前的类型解释最终文本。
        const previous=this.paramEdits.get(field);
        if (committed) this.paramEdits.delete(field);
        let parsed;
        try { parsed=binding ? value : paramValue(value,previous); }
        catch (error) {
          field.value=value;
          this.markVisualField(field,error);
          throw error;
        }
        step.params={...step.params,[key]:parsed};
      },false);
      if (field.value!==value) field.value=value;
      if (this.invalidFields.get(this.selected)?.has(visualFieldKey(field))) this.markVisualField(field);
      if (binding) source.value='';
    }
    addParam() {
      const key=this.inspector.querySelector('[data-wf-param-name]').value.trim();
      const value=this.inspector.querySelector('[data-wf-param-value]').value;
      this.editVisual(step=>{
        if (kind(step)!=='skill') throw new Error('当前节点没有技能参数');
        if (!key || Object.hasOwn(step.params || {},key)) throw new Error('请填写尚未使用的参数名');
        step.params={...step.params,[key]:paramValue(value)};
      });
    }
    nodePreview(step) {
      const type=kind(step);
      const params=Object.entries(step.params || {}).slice(0,3).map(([key,value])=>key+'='+paramText(value).slice(0,48));
      const preview=type==='skill' ? [step.skill,...params].join(' · ')
        : type==='agent' ? [step.agent,step.task].filter(Boolean).join(' · ')
        : step.prompt || step.content || '';
      return String(preview).slice(0,200);
    }
    updateNodePreview(step) {
      const node=this.nodeElements.get(step.id), type=kind(step);
      const header=node.querySelector('.wf-graph-node-head'), title=step.label || step.title || step.id;
      header.textContent=title;header.title=title;
      node.querySelector('.wf-graph-node-body').textContent=this.nodePreview(step);
      const previousKind=node.className.split(' ').find(cls=>cls.startsWith('kind-'));
      if (previousKind!==`kind-${type}`) {
        node.classList.remove(previousKind);
        node.classList.add(`kind-${type}`);
        node.querySelector('.wf-graph-badge').textContent=badges[type];
      }
    }
    renderNodes() {
      const outgoing=new Map();
      for (const {from} of this.model.edges()) outgoing.set(from,(outgoing.get(from) || 0)+1);
      this.nodes.innerHTML=this.model.spec.steps.map(step=>{
        const id=escape(step.id), title=escape(step.label || step.title || step.id), type=kind(step);
        return `<article class="wf-graph-node kind-${type}${step.id===this.selected?' selected':''}" data-node-id="${id}">
          <div class="wf-graph-badges"><span class="wf-graph-badge">${badges[type]}</span><span class="wf-graph-run-badge" hidden></span></div>
          <button type="button" class="wf-graph-node-head" title="${title}" aria-label="选择节点 ${id}" aria-pressed="${step.id===this.selected}">${title}</button>
          <div class="wf-graph-node-body">${escape(this.nodePreview(step))}</div>
          <div class="wf-graph-node-flow">入 ${step.depends_on?.length || 0} · 出 ${outgoing.get(step.id) || 0}</div>
          ${approvalButtons}
          <button type="button" class="wf-graph-port in" data-port="in" title="输入端口 ${id}" aria-label="输入端口 ${id}"></button>
          <button type="button" class="wf-graph-port out" data-port="out" title="输出端口 ${id}" aria-label="输出端口 ${id}"></button>
        </article>`;
      }).join('');
      this.nodeElements=new Map([...this.nodes.querySelectorAll('.wf-graph-node')].map(node=>[node.dataset.nodeId,node]));
      for (const id of this.nodeElements.keys()) this.positionNode(id);
      this.highlightPorts();
      if (this.runSnapshot) this.renderNodeStates();
    }
    render() { this.renderNodes();this.renderInspector();this.redraw(); }
    positionNode(id) {
      const {x,y}=this.model.positions.get(id);
      this.nodeElements.get(id).style.transform=`translate(${x}px, ${y}px)`;
    }
    selectNode(id) {
      if (this.selected===id) return;
      this.capture();
      this.selected=id;
      for (const [nodeId,node] of this.nodeElements) {
        if (id===nodeId) node.classList.add('selected');
        else node.classList.remove('selected');
        node.querySelector('.wf-graph-node-head').setAttribute('aria-pressed',String(id===nodeId));
      }
      this.renderInspector();
      if (this.runSnapshot) this.inspector.scrollTop=0;
    }
    anchor(id,port) {
      const button=this.nodeElements.get(id).querySelector('.'+port),r=button.getBoundingClientRect();
      return this.view.screenToWorld(r.left+r.width/2,r.top+r.height/2);
    }
    path(start,end,preview=false) {
      const path=document.createElementNS('http://www.w3.org/2000/svg','path'),dx=Math.max(40,Math.abs(end.x-start.x)/2);
      path.setAttribute('d',`M ${start.x} ${start.y} C ${start.x+dx} ${start.y}, ${end.x-dx} ${end.y}, ${end.x} ${end.y}`);path.setAttribute('class',preview?'preview':'dependency');path.setAttribute('marker-end','url(#'+this.arrow+')');this.svg.appendChild(path);
      return {path,dx};
    }
    redraw() {
      this.svg.innerHTML=`<defs><marker id="${this.arrow}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" /></marker></defs>`;
      this.edgePaths=[];
      const anchors=new Map();
      const anchor=(id,port)=>{
        const key=id+':'+port;
        if (!anchors.has(key)) anchors.set(key,this.anchor(id,port));
        return anchors.get(key);
      };
      const handles=[], placed=[];
      const collides=({x,y})=>placed.some(p=>Math.hypot(p.x-x,p.y-y)<24);
      for (const {from,to} of this.model.edges()) {
        const start=anchor(from,'out'), end=anchor(to,'in');
        const {path,dx}=this.path(start,end);
        this.edgePaths.push({from,to,path});
        const point=t=>{
          const weight=t*t*(3-2*t);
          return {x:start.x+(end.x-start.x)*weight+3*dx*t*(1-t)*(1-2*t),y:start.y+(end.y-start.y)*weight};
        };
        let position;
        for (const t of [.5,.38,.62,.28,.72,.15,.85,.05,.95]) {
          const candidate=point(t);
          if (!collides(candidate)) { position=candidate; break; }
        }
        // 重叠的短连线可能没有足够的弧长，给其余按钮留出点击空间。
        if (!position) {
          position=point(.5);
          while (collides(position) && position.y+24!==position.y) position.y+=24;
        }
        placed.push(position);
        const title=`点击断开连线 ${from} → ${to}`;
        handles.push(`<button type="button" class="wf-graph-edge-remove" data-wf-edge-remove="${escape(from+'->'+to)}" title="${escape(title)}" aria-label="${escape(title)}" style="left:${position.x}px;top:${position.y}px">×</button>`);
      }
      this.edgeControls.innerHTML=handles.join('');
      this.renderEdgeStates();
    }
    previewWire(end) {
      this.svg.querySelector('.preview')?.remove();
      if (this.pending && end) this.path(this.anchor(this.pending,'out'),end,true);
    }
    highlightPorts() {
      const valid=new Set(this.pending ? this.model.connectionOptions(this.pending).map(step=>step.id) : []);
      for (const [id,node] of this.nodeElements) {
        const input=node.querySelector('.in'), output=node.querySelector('.out');
        if (valid.has(id)) input.classList.add('is-target');
        else input.classList.remove('is-target');
        if (this.pending===id) output.classList.add('is-source');
        else output.classList.remove('is-source');
      }
    }
    setPending(id) {
      this.pending=id;
      this.highlightPorts();
      this.previewWire(null);
      if (id) this.message('选择目标输入端口，Escape 可取消。');
    }
    connect(from,to) {
      this.capture();
      this.model.connect(from,to);
      this.syncDependencyDraft(from,to);
      this.changed();this.render();
    }
    connectPending(to) {
      if (!this.pending) return;
      const from=this.pending;
      this.setPending(null);
      try { this.connect(from,to); } catch (error) { this.message(error.message); }
    }
    disconnect(from,to) {
      this.capture();
      const steps=this.model.spec.steps, upstream=new Map(steps.map(step=>[step.id,step.depends_on || []]));
      if (!upstream.get(to)?.includes(from)) return false;
      const drafts=new Map();
      for (const [id,raw] of this.drafts) {
        try { drafts.set(id,JSON.parse(raw)); }
        catch {
          if (id!==to) continue;
          this.message(`节点 ${to} 的高级 JSON 存在语法错误，请先修复后再断开连线`);
          return false;
        }
      }
      const downstream=new Map(steps.map(step=>[step.id,[]]));
      for (const edge of this.model.edges()) downstream.get(edge.from).push(edge.to);
      const affected=reachable(to,id=>downstream.get(id));
      const ancestors=reachable(from,id=>upstream.get(id));
      const remaining=upstream.get(to).filter(id=>id!==from);
      for (const step of steps) {
        if (!affected.has(step.id)) continue;
        const stillReachable=reachable(step.id,id=>id===to ? remaining : upstream.get(id));
        for (const ancestor of ancestors) {
          if (stillReachable.has(ancestor) || !(refs(step,ancestor) || refs(drafts.get(step.id),ancestor))) continue;
          this.message(`无法断开 ${from} → ${to}：下游节点 ${step.id} 仍引用了 \${steps.${ancestor}.*}，请先修改引用或保留其他依赖路径`);
          return false;
        }
      }
      this.model.disconnect(from,to);
      this.syncDependencyDraft(from,to,true);
      this.changed();this.render();
      return true;
    }
    pointerDown(e) {
      if (this.busy || this.gesture || e.button!==0) return;
      const port=e.target.closest('[data-port]');
      if (port?.dataset.port==='in' || e.target.closest('[data-wf-edge-remove]')) return;
      const node=e.target.closest('.wf-graph-node');
      if (node && !port && e.target.closest('button') && !e.target.closest('.wf-graph-node-head')) return;
      let id=node?.dataset.nodeId;
      const wasSelected=id && id===this.selected, active=document.activeElement;
      if (this.inspector.contains?.(active)) active.blur();
      if (wasSelected) id=this.selected;
      const x=e.clientX, y=e.clientY;
      this.gesture={pointerId:e.pointerId, id, mode:port?'wire':id?'node':'pan', x, y, lastX:x, lastY:y, moved:false};
      if (port) {
        this.vp.focus?.({preventScroll:true});
        this.setPending(id);
      } else if (id) {
        this.selectNode(id);
        this.gesture.origin={...this.model.positions.get(id)};
        this.gesture.start=this.view.screenToWorld(x,y);
      }
      this.vp.setPointerCapture(e.pointerId);
    }
    pointerMove(e) {
      const drag=this.gesture;
      if (!drag || drag.pointerId!==e.pointerId || this.busy) return;
      const x=e.clientX, y=e.clientY;
      if (!drag.moved && Math.hypot(x-drag.x,y-drag.y)<4) return;
      drag.moved=true;
      if (drag.mode==='node') {
        const point=this.view.screenToWorld(x,y);
        this.model.move(drag.id,drag.origin.x+point.x-drag.start.x,drag.origin.y+point.y-drag.start.y,!e.altKey);
        this.positionNode(drag.id);
        this.redraw();
      } else if (drag.mode==='wire') {
        this.previewWire(this.view.screenToWorld(x,y));
      } else {
        this.view.pan(x-drag.lastX,y-drag.lastY);
      }
      drag.lastX=x; drag.lastY=y;
    }
    pointerEnd(e, cancelled = false) {
      const drag=this.gesture;
      if (!drag || drag.pointerId!==e.pointerId) return;
      this.gesture=null;
      if (drag.mode==='node' && drag.moved) this.changed();
      if (drag.mode!=='wire') return;
      if (!cancelled && drag.moved && !this.busy) {
        const input=document.elementFromPoint(e.clientX,e.clientY)?.closest('[data-port]');
        if (input?.dataset.port==='in' && input.closest('.wf-graph-viewport')===this.vp) {
          this.connectPending(input.closest('.wf-graph-node').dataset.nodeId);
          return;
        }
      }
      if (cancelled || drag.moved) {
        this.setPending(null);
        this.message('已取消连线。');
      }
    }
    listen(target,type,fn,options) { target.addEventListener(type,fn,options);this.listeners.push([target,type,fn]); }
    destroy() {
      this.clearOutputPreview();
      this.listeners.forEach(([target,type,fn])=>target.removeEventListener(type,fn));this.listeners=[];
    }
    bind() {
      this.listen(this.host,'focusin',async e=>{
        const picker=e.target.closest('[data-wf-skill-picker]');
        if(!picker || this.busy) return;
        await loadPluginCatalog();
        if(!this.busy && picker===this.inspector.querySelector('[data-wf-skill-picker]')) {
          picker.innerHTML=this.pluginOptions(this.model.step(this.selected).skill || '');
        }
      });
      this.listen(this.host,'input',e=>{
        if (this.busy || e.isComposing) return;
        const field=e.target, {wfVfield,wfParamKey}=field.dataset;
        try {
          if (wfParamKey!==undefined) this.changeParam(field,false);
          else if (['label','prompt','task','agent'].includes(wfVfield)) this.changeVisualField(field);
          else if (deferredVisualFields.has(wfVfield) && this.invalidFields.get(this.selected)?.has(wfVfield)
              && !this.hasPendingVisualValue(field,this.model.step(this.selected))) this.markVisualField(field);
        }
        catch (error) { this.message('未修改：'+error.message); }
      });
      this.listen(this.host,'change',e=>{
        if (this.busy) return;
        const field=e.target, {wfVfield,wfParamKey,wfParamBinding}=field.dataset;
        const {value}=field;
        try {
          if (field.closest('[data-wf-skill-picker]')) this.changePlugin(value);
          else if (wfVfield) this.changeVisualField(field);
          else if (wfParamKey!==undefined || (wfParamBinding!==undefined && value)) this.changeParam(field,true);
          else if (value && field.closest('[data-wf-add-upstream]')) {
            this.applyInspector();
            this.connect(value,this.selected);
          } else if (value && field.closest('[data-wf-add-downstream]')) {
            this.applyInspector();
            this.connect(this.selected,value);
          }
        } catch(error) {
          const step=this.model.step(this.selected);
          if (deferredVisualFields.has(wfVfield)) {
            this.markVisualField(field,error);
          } else if (field.closest('select')) {
            field.value=wfVfield==='type' ? kind(step) : field.closest('[data-wf-skill-picker]') ? step.skill || '' : '';
          } else if (wfParamKey!==undefined && !this.invalidFields.get(this.selected)?.has(visualFieldKey(field))) {
            field.value=paramText(step.params?.[wfParamKey]) ?? '';
          }
          this.message('未修改：'+error.message);
        }
      });
      this.listen(this.host,'click',e=>{
        if(this.busy)return;
        try {
          const closest=selector=>e.target.closest(selector);
          const add=closest('[data-wf-add]'), zoom=closest('[data-wf-zoom]'), port=closest('[data-port]');
          const node=closest('.wf-graph-node'), action=closest('[data-wf-graph-action]');
          const upstream=closest('[data-wf-disconnect]'), downstream=closest('[data-wf-disconnect-down]');
          const edge=closest('[data-wf-edge-remove]'), variable=closest('[data-wf-insert-var]');
          const paramRemove=closest('[data-wf-param-remove]');
          const decision=closest('[data-wf-canvas-decision]');
          if (decision) {
            const approval=this.approval;
            if (!decision.disabled && approval?.step_id===(node?.dataset.nodeId || this.selected))
              return this.runHandlers.decideApproval?.(approval,decision.dataset.wfCanvasDecision==='approve');
          } else if (closest('[data-wf-canvas-output]')) return this.previewOutput();
          else if (add) {
            this.capture();
            const last=this.model.positions.get(this.model.spec.steps.at(-1).id);
            this.selected=this.model.add(add.dataset.wfAdd,last.x+300,last.y,this.useAcademicDefaults);
            this.changed();this.render();this.view.fit([...this.model.positions.values()]);
          } else if (zoom) {
            const mode=zoom.dataset.wfZoom;
            const r=this.vp.getBoundingClientRect();
            if (mode==='fit') this.view.fit([...this.model.positions.values()]);
            else this.view.zoom(mode==='in'?1.2:1/1.2,r.left+r.width/2,r.top+r.height/2);
          } else if (closest('[data-wf-auto-layout]')) {
            this.capture();
            const positions=this.model.autoLayout();
            this.changed();this.render();this.view.fit([...positions.values()]);
          } else if (port) {
            const id=node.dataset.nodeId;
            if (port.dataset.port==='out') this.setPending(id);
            else this.connectPending(id);
          } else if (node && (!closest('button') || closest('.wf-graph-node-head'))) this.selectNode(node.dataset.nodeId);
          else if (upstream) this.disconnect(upstream.dataset.wfDisconnect,this.selected);
          else if (downstream) this.disconnect(this.selected,downstream.dataset.wfDisconnectDown);
          else if (edge) this.disconnect(...edge.dataset.wfEdgeRemove.split('->'));
          else if (variable) this.insertVariable(variable.dataset.wfInsertVar);
          else if (paramRemove) this.editVisual(step=>{
            if (kind(step)==='skill' && step.params) delete step.params[paramRemove.dataset.wfParamRemove];
          });
          else if (closest('[data-wf-param-add]')) this.addParam();
          else if (closest('[data-wf-insert]')) this.insertAfterSelection();
          else if (action) {
            const mode=action.dataset.wfGraphAction;
            if (mode==='update') { this.applyInspector();return; }
            this.capture();
            if (mode==='remove') {
              this.model.remove(this.selected);
              this.drafts.delete(this.selected);
              this.invalidFields.delete(this.selected);
              if (this.pending===this.selected) this.setPending(null);
              this.selected=null;
            } else this.model.reorder(this.selected,mode==='up'?-1:1);
            this.changed();this.render();
          }
        } catch(error){this.message('未修改：'+error.message);}
      });
      this.listen(this.host,'dragstart',e=>{const add=e.target.closest('[data-wf-add]');if(add)e.dataTransfer.setData('application/x-workflow-step',add.dataset.wfAdd);});
      this.listen(this.vp,'dragover',e=>{if(!this.busy&&e.dataTransfer.types.includes('application/x-workflow-step'))e.preventDefault();});
      this.listen(this.vp,'drop',e=>{e.preventDefault();if(this.busy)return;const type=e.dataTransfer.getData('application/x-workflow-step');if(!types.includes(type))return;this.capture();const p=this.view.screenToWorld(e.clientX,e.clientY);this.selected=this.model.add(type,p.x,p.y,this.useAcademicDefaults);this.changed();this.render();});
      this.listen(this.vp,'wheel',e=>{e.preventDefault();if(e.ctrlKey||e.metaKey)this.view.zoom(e.deltaY<0?1.1:1/1.1,e.clientX,e.clientY);else this.view.pan(-e.deltaX,-e.deltaY);},{passive:false});
      this.listen(this.host,'keydown',e=>{
        if(e.key==='Escape' && this.pending){this.setPending(null);this.message('已取消连线。');}
      });
      this.listen(this.vp,'pointerdown',e=>this.pointerDown(e));
      this.listen(this.vp,'pointermove',e=>this.pointerMove(e));
      this.listen(this.vp,'pointerup',e=>this.pointerEnd(e));
      this.listen(this.vp,'pointercancel',e=>this.pointerEnd(e,true));
      this.listen(this.vp,'lostpointercapture',e=>this.pointerEnd(e,true));
    }
  }
  window.WorkflowGraph={Model,Viewport,Editor,checkGraph,pendingApproval,approvalEvidence};
})();
