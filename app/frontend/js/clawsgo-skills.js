/* 能力中心里的 ClawsGO 本地技能执行表单。 */
(() => {
  'use strict';
  const maxCsvBytes = 256 * 1024;
  let catalogRequest;

  function el(tag, text, attrs = {}) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
    return node;
  }

  async function json(path, options) {
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || data.detail || '读取失败');
    return data;
  }

  function catalog() {
    catalogRequest ||= json('/api/assets/clawsgo-skills').catch(error => {
      catalogRequest = undefined;
      throw error;
    });
    return catalogRequest;
  }

  function addStyles() {
    if (document.getElementById('clawsgo-skill-styles')) return;
    const style = el('style', `@layer components {
      .clawsgo-fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr)); gap:0 12px; border:0; padding:0; min-width:0; }
      .clawsgo-fields .clawsgo-csv { grid-column:1/-1; }
      .clawsgo-fields textarea { min-height:110px; font-family:var(--font-mono,monospace); }
      .clawsgo-table { overflow:auto; max-height:340px; }
      .clawsgo-table table { border-collapse:collapse; width:100%; }
      .clawsgo-table :is(th,td) { text-align:left; vertical-align:top; padding:7px 10px; border-bottom:1px solid var(--border); }
      .clawsgo-table th { color:var(--fg-strong); }
      .clawsgo-frame { display:block; width:100%; height:560px; border:1px solid var(--border); border-radius:6px; background:white; }
      .clawsgo-result h4 { margin:14px 0 4px; }
      .clawsgo-result .as-row { margin-block:6px; }
      .clawsgo-skill-status:empty { display:none; }
    }`,{id:'clawsgo-skill-styles'});
    document.head.appendChild(style);
  }

  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    el('a', '', {href:url, download:name}).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function csvCell(value) {
    let text = value == null ? '' : String(value);
    if (typeof value === 'string' && /^\s*[=+@-]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"','""') + '"';
  }

  function showResult(region, result, onUse) {
    region.replaceChildren(el('p', result.summary));
    for (const [index, part] of (result.tables || []).entries()) {
      const table = el('table'), header = el('thead'), body = el('tbody'), columns = el('tr');
      part.columns.forEach(label => columns.append(el('th', label, {scope:'col'})));
      header.append(columns);
      for (const values of part.rows.slice(0, 40)) {
        const row = el('tr');
        values.forEach(value => row.append(el('td', value == null ? '—' : String(value))));
        body.append(row);
      }
      table.append(header, body);
      const holder = el('div', null, {class:'clawsgo-table', tabindex:'0', 'aria-label':part.title});
      holder.append(table);
      region.append(el('h4',part.title), holder);
      const save = el('button','下载完整 CSV', {type:'button'});
      save.addEventListener('click', () => {
        const content = [part.columns, ...part.rows].map(row => row.map(csvCell).join(',')).join('\r\n');
        download('nexus-skill-' + (index + 1) + '.csv', '\ufeff' + content, 'text/csv;charset=utf-8');
      });
      const controls = el('div', null, {class:'as-row'});
      controls.append(save);
      if (part.rows.length > 40) controls.append(el('span', '显示前 40 行，共 ' + part.rows.length + ' 行', {class:'as-muted'}));
      region.append(controls);
    }
    if (result.details?.length) {
      const proof = el('ol');
      result.details.forEach(step => proof.append(el('li',step)));
      region.append(proof);
    }
    if (result.artifact?.media_type === 'text/html') {
      const preview = el('iframe', null, {title:'交互式社区网络图',sandbox:'allow-scripts',class:'clawsgo-frame'});
      preview.srcdoc = result.artifact.content;
      const save = el('button','下载交互图 HTML',{type:'button'});
      save.addEventListener('click', () => download(result.artifact.filename, result.artifact.content, 'text/html;charset=utf-8'));
      region.append(preview, save);
    }
    if (typeof onUse === 'function') {
      const use = el('button','带入对话',{type:'button'});
      use.addEventListener('click', () => {
        const tables = (result.tables || []).map(part =>
          [part.title, part.columns.join(' ｜ '), ...part.rows.slice(0, 8).map(row => row.join(' ｜ '))].join('\n'));
        onUse([result.summary, ...tables, ...(result.details || [])].join('\n\n'));
      });
      const actions = el('div',null,{class:'as-row'});
      actions.append(use);
      region.append(actions);
    }
  }

  function missingSection(data, onImport) {
    const group = el('details',null,{class:'as-box'});
    group.append(el('summary','原始技能包和待迁移示例'));
    const packages = el('ul');
    data.missing_packages.forEach(([name, description]) => {
      const item = el('li');
      item.append(el('strong',name),el('p',description,{class:'as-muted'}));
      packages.append(item);
    });
    group.append(el('h4','缺少原始技能包'),packages);
    if (typeof onImport === 'function') {
      const button = el('button','导入已有技能包',{type:'button'});
      button.addEventListener('click', onImport);
      group.append(button);
    }
    const pending = el('ul');
    data.pending_examples.forEach(([scope, examples, reason]) => pending.append(el('li', scope + ' · ' + examples + '。' + reason)));
    group.append(el('h4','其他暂未跑通的示例'),pending);
    return group;
  }

  function addCsv(fields, label, input, status) {
    const container = el('div',null,{class:'clawsgo-csv'});
    const file = el('input',null,{type:'file',accept:'.csv,text/csv','aria-label':'选择本地 CSV 文件'});
    file.addEventListener('change', async () => {
      const selected = file.files?.[0];
      if (!selected) return;
      if (selected.size > maxCsvBytes) {
        status.textContent = 'CSV 文件不能超过 256 KiB。';
        return;
      }
      try {
        const content = new TextDecoder('utf-8',{fatal:true}).decode(await selected.arrayBuffer());
        if (input.isConnected && file.files?.[0] === selected) {
          input.value = content;
          status.textContent = '已载入 ' + selected.name;
        }
      } catch {
        status.textContent = '无法读取文件，请保存为 UTF-8 CSV。';
      }
    });
    container.append(label,file);
    fields.append(container);
  }

  function render(area, data, options) {
    const form = el('form',null,{class:'as-box'});
    const picker = el('select'), pickerLabel = el('label','选择技能');
    data.skills.forEach(skill => picker.append(el('option',skill.title,{value:skill.name})));
    pickerLabel.append(picker);
    const body = el('div'), output = el('section',null,{class:'clawsgo-result','aria-label':'技能结果'});
    form.append(pickerLabel,body);
    area.replaceChildren(form,output,missingSection(data,options.onImport));
    let revision = 0;
    function selectSkill() {
      revision++;
      const skill = data.skills.find(item => item.name === picker.value);
      output.replaceChildren();
      body.replaceChildren(el('p',skill.description),el('p','本地实现 · ' + skill.reference,{class:'as-muted'}));
      const inputArea = el('fieldset',null,{class:'clawsgo-fields','aria-label':'技能输入'});
      const inputs = new Map();
      const status = el('p','',{role:'status',class:'clawsgo-skill-status'});
      for (const field of skill.fields) {
        const type = field.type;
        const input = el(type === 'csv' ? 'textarea' : 'input',null,type === 'csv'
          ? {rows:'6',spellcheck:'false'} : {type:type === 'number' ? 'number' : 'text'});
        inputs.set(field.key,input);
        const label = el('label',field.label);
        label.append(input);
        if (type === 'csv') addCsv(inputArea,label,input,status);
        else inputArea.append(label);
      }

      const run = el('button','运行技能',{type:'submit'});
      const example = el('button','运行示例',{type:'button'});
      run.disabled = example.disabled = !skill.available;
      if (!skill.available) status.textContent = '本机缺少运行依赖 · ' + skill.missing_dependencies.join('、');
      const controls = el('div',null,{class:'as-row'});
      controls.append(run,example);
      body.append(inputArea,controls,status);
      async function execute() {
        if (run.disabled) return;
        const params = Object.fromEntries([...inputs].map(([key,input]) => [key,input.value.trim()]));
        if (Object.values(params).some(value => !value)) {
          status.textContent = '请填写所有输入，或先运行示例。';
          return;
        }
        if (skill.name === 'clawsgo_network_html') params.include_html = true;
        const ticket = revision;
        output.replaceChildren();
        run.disabled = example.disabled = inputArea.disabled = true;
        status.textContent = '正在本机运行…';
        try {
          const result = await json('/api/skills/run/' + encodeURIComponent(skill.name), {
            method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(params),
          });
          if (ticket !== revision || !form.isConnected) return;
          showResult(output,result.result,options.onUse);
          status.textContent = '运行完成。';
        } catch (error) {
          if (ticket === revision) status.textContent = error.message;
        } finally {
          if (ticket === revision) run.disabled = example.disabled = inputArea.disabled = false;
        }
      }
      form.onsubmit = event => { event.preventDefault(); void execute(); };
      example.addEventListener('click', () => {
        Object.entries(skill.sample).forEach(([key, value]) => { inputs.get(key).value = value; });
        void execute();
      });
    }
    picker.addEventListener('change',selectSkill);
    selectSkill();
  }

  function mount(area, options = {}) {
    addStyles();
    const status = el('p','正在读取本机技能…',{role:'status'});
    area.replaceChildren(status);
    return catalog().then(data => {
      if (area.isConnected) render(area,data,options);
    }).catch(error => {
      if (!area.isConnected) return;
      status.textContent = error.message;
      const retry = el('button','重新加载技能',{type:'button'});
      retry.addEventListener('click', () => void mount(area,options));
      area.append(retry);
    });
  }

  window.ClawsgoSkills = Object.freeze({mount});
})();
