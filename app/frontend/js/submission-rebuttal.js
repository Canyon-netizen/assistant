/* 投稿自查和逐条回复在课题内保存，编辑中的内容随课题保留。 */
(function () {
  'use strict';

  const PANELS = {
    check: {
      endpoint: 'submission-checks',
      record: 'check',
      label: '📤 投稿前全项自查',
      submit: '运行投稿前自查',
      copy: '复制 Markdown 自查报告',
      empty: '尚无投稿自查报告。',
      fields: [
        ['title', 'title', '标题'],
        ['venue', 'venue', '目标会议', 'text', 'NeurIPS 2026 / ICLR 2027'],
        ['path', 'manuscript_path', '本地稿件路径（可选 .tex / .md）'],
        ['text', 'manuscript_text', '论文草稿正文', 'textarea'],
        ['exp', 'experiment_notes', '实验与消融说明', 'textarea'],
        ['llm', 'use_llm', '使用当前模型深度审稿', 'checkbox']
      ]
    },
    reb: {
      endpoint: 'rebuttals',
      record: 'rebuttal',
      label: '🛡️ 审稿意见拆解与 Rebuttal',
      submit: '拆解意见并生成 Rebuttal 草稿',
      copy: '复制完整 Rebuttal Markdown',
      empty: '尚无 Rebuttal 记录。',
      fields: [
        ['title', 'title', '轮次标题'],
        ['venue', 'venue', '目标会议'],
        ['comments', 'reviewer_comments', '审稿人原始意见', 'textarea', '', true],
        ['summary', 'manuscript_summary', '论文核心方法与已有指标摘要', 'textarea'],
        ['evidence', 'new_evidence', 'Rebuttal 期间新增实验证据（可选）', 'textarea'],
        ['llm', 'use_llm', '使用当前模型逐条拆解与起草', 'checkbox']
      ]
    }
  };
  const CHECK_LABELS = {pass: '✅ 通过', warn: '⚠️ 需关注', fail: '❌ 阻断'};
  const READINESS_LABELS = {
    ready: '✅ 可直接投稿', minor_revision: '⚠️ 建议小修后投稿', major_revision: '🔧 建议大修后投稿'
  };
  const ITEM_STATUSES = {todo: '待处理', running_exp: '补实验中', drafted: '已拟回复', done: '已定稿'};
  const CATEGORIES = {
    experiment: '需补实验', clarification: '澄清说明', related_work: '相关工作',
    limitation: '局限性', limitations: '局限性'
  };
  const ITEM_FIELDS = ['status', 'response_draft', 'evidence_note'];
  const projects = new Map();
  const bound = new WeakSet();
  let active;

  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[c]);
  const string = value => typeof value === 'string' ? value : '';
  const formatTime = value => {
    if (typeof value === 'string') return value;
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
      const d = new Date(value * 1000);
      if (!Number.isNaN(d.getTime())) {
        const pad = n => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
      }
    }
    return '';
  };
  const validId = value => Boolean(string(value).trim());
  const endpoint = (state, key) => '/api/research-projects/' + encodeURIComponent(state.id) + '/' + PANELS[key].endpoint;
  const isMounted = state => active?.state === state && active.container.isConnected !== false;
  const currentRecord = panel => panel.records?.find(record => record.id === panel.selected);
  const itemKey = (record, item) => JSON.stringify([record.id, item.id]);

  function newPanel() {
    return {form: {use_llm: true}, records: null, selected: '', loading: false, busy: false, readError: '', message: ''};
  }

  async function request(url, method = 'GET', body, timeout = 8000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, {
        method, signal: controller.signal,
        ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      });
      const data = await response.json();
      if (!response.ok || data?.status !== 'ok') {
        throw new Error(string(data?.detail) || '服务未返回有效回执');
      }
      return data;
    } catch (error) {
      if (controller.signal.aborted) throw new Error(`等待超过 ${timeout / 1000} 秒`);
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function validItem(item) {
    return validId(item?.id) && typeof item.concern === 'string' && Object.hasOwn(ITEM_STATUSES, string(item.status))
      && typeof item.needs_experiment === 'boolean'
      && (item.linked_task_id == null || item.linked_task_id === '' || validId(item.linked_task_id));
  }

  function validRecord(record, state, key) {
    if (!validId(record?.id) || record.project_id !== state.id || typeof record.markdown !== 'string') return false;
    if (key === 'check') {
      return Array.isArray(record.checklist) && record.checklist.every(row => row &&
        typeof row.label === 'string' && Object.hasOwn(CHECK_LABELS, string(row.status)) && typeof row.detail === 'string');
    }
    return Array.isArray(record.items) && record.items.every(validItem)
      && new Set(record.items.map(item => item.id)).size === record.items.length;
  }

  function fieldMarkup(key, [id, name, label, type = 'text', placeholder = '', required = false]) {
    const attrs = `id="sr-${key}-${id}" data-sr-field="${name}"`;
    if (type === 'checkbox') {
      return `<label class="sr-option"><input type="checkbox" ${attrs}> <span>${label}</span></label>`;
    }
    return `<label${type === 'textarea' ? ' class="sr-wide"' : ''}><span>${label}</span>
      ${type === 'textarea' ? `<textarea ${attrs} rows="${required ? 6 : 3}"${required ? ' required' : ''}></textarea>`
        : `<input type="text" ${attrs}${placeholder ? ` placeholder="${placeholder}"` : ''}>`}</label>`;
  }

  function panelMarkup(key, config) {
    return `<section id="sr-panel-${key}" data-sr-panel="${key}" aria-labelledby="sr-toggle-${key}">
      <form class="sr-form" data-sr-form="${key}">
        <div class="sr-fields">${config.fields.map(field => fieldMarkup(key, field)).join('')}</div>
        <button type="submit" class="sr-primary" data-sr-submit="">${config.submit}</button>
      </form>
      <p class="sr-feedback" data-sr-message="" role="status"></p>
      <div class="sr-history" data-sr-history=""></div>
    </section>`;
  }

  function populate(root, attribute, values) {
    for (const field of root.querySelectorAll(attribute)) {
      const name = field.dataset.srField || field.dataset.srEdit;
      if (name === 'use_llm') field.checked = values[name];
      else field.value = string(values[name]);
    }
  }

  function syncPanels(state) {
    const {container} = active;
    for (const button of container.querySelectorAll('[data-sr-switch]')) {
      button.setAttribute('aria-pressed', String(button.dataset.srSwitch === state.tab));
    }
    for (const panel of container.querySelectorAll('[data-sr-panel]')) {
      panel.hidden = panel.dataset.srPanel !== state.tab;
    }
  }

  function historyMarkup(panel, config) {
    if (panel.loading && !panel.records) return '<p class="sr-muted" role="status">正在读取历史记录…</p>';
    const error = panel.readError ? `<p class="sr-notice" role="status">历史记录读取失败：${esc(panel.readError)}</p>` : '';
    const records = panel.records || [];
    const controls = records.length ? `<label class="sr-history-select"><span>历史记录</span><select data-sr-select="">
      ${records.map(record => `<option value="${esc(record.id)}"${record.id === panel.selected ? ' selected' : ''}>${
        [string(record.title) || '未命名记录', string(record.venue), formatTime(record.created_at)].filter(Boolean).map(esc).join(' · ')
      }</option>`).join('')}</select></label>` : '';
    return `${error}<div class="sr-toolbar">${controls}
      <button type="button" data-sr-action="reload"${panel.loading || panel.busy ? ' disabled' : ''}>${panel.loading ? '正在读取…' : panel.readError ? '重试读取' : '重新读取历史'}</button>
      </div>${panel.records && !records.length && !panel.readError ? `<p class="sr-muted">${config.empty}</p>` : ''}`;
  }

  function degradation(record, fallback = '') {
    const note = string(record.degradation_note) || fallback;
    return note ? `<p class="sr-notice">${esc(note)}</p>` : '';
  }

  function readiness(review) {
    const groups = [
      ['strengths', '亮点'], ['weaknesses', '薄弱点'], ['must_fix', '必须修改'],
      ['nice_to_have', '建议改进'], ['venue_notes', '会议适配建议']
    ];
    const rawSummary = string(review.overall_readiness);
    const summary = Object.hasOwn(READINESS_LABELS, rawSummary) ? READINESS_LABELS[rawSummary] : rawSummary;
    const details = groups.map(([key, label]) => {
      const values = (Array.isArray(review[key]) ? review[key] : [review[key]]).map(string).filter(Boolean);
      return values.length ? `<section><h5>${label}</h5><ul>${values.map(value => `<li>${esc(value)}</li>`).join('')}</ul></section>` : '';
    }).join('');
    if (!summary && !details) return '';
    return `<section class="sr-readiness"><h4>模型审稿摘要</h4>
      ${summary ? `<p class="sr-text">${esc(summary)}</p>` : ''}
      <div class="sr-readiness-grid">${details}</div></section>`;
  }

  function copyButton(record, config) {
    return `<button type="button" data-sr-action="copy"${record.markdown.trim() ? '' : ' disabled'}>${config.copy}</button>`;
  }

  function checkReport(record) {
    const review = record.llm_review ? readiness(record.llm_review) : '';
    return `<section class="sr-report" aria-label="投稿自查报告">
      <div class="sr-toolbar sr-report-head"><h3>${esc(string(record.title) || '投稿自查报告')}</h3>${copyButton(record, PANELS.check)}</div>
      ${degradation(record, review ? '' : '本次报告仅包含规则自查。')}
      ${record.checklist.length ? `<ul class="sr-checklist">${record.checklist.map(row => `<li>
        <span class="sr-badge sr-${esc(row.status)}">${CHECK_LABELS[row.status]}</span>
        <div><strong>${esc(row.label)}</strong><p class="sr-text">${esc(row.detail)}</p></div>
      </li>`).join('')}</ul>` : '<p class="sr-muted">报告中没有检查条目。</p>'}
      ${review}</section>`;
  }

  function rebuttalCard(item, values, panel, message, index) {
    const severity = string(item.severity);
    const major = severity.toLowerCase() === 'major';
    const minor = severity.toLowerCase() === 'minor';
    const category = string(item.category);
    const categoryLabel = Object.hasOwn(CATEGORIES, category) ? CATEGORIES[category] : category;
    const disabled = panel.busy || panel.loading ? ' disabled' : '';
    return `<article class="sr-item" data-sr-item="${esc(item.id)}" aria-label="审稿意见 ${index + 1}">
      <div class="sr-tags">
        <span class="sr-badge">${esc(string(item.reviewer) || '审稿人未标明')}</span>
        ${severity ? `<span class="sr-badge${major ? ' sr-warn' : ''}">${esc(major ? 'Major' : minor ? 'Minor' : severity)}</span>` : ''}
        ${categoryLabel ? `<span class="sr-badge">${esc(categoryLabel)}</span>` : ''}
        ${item.needs_experiment && categoryLabel !== '需补实验' ? '<span class="sr-badge sr-warn">需补实验</span>' : ''}
      </div>
      <p class="sr-text sr-concern">${esc(item.concern)}</p>
      ${string(item.suggested_experiment) ? `<div class="sr-experiment"><strong>建议补充实验</strong>
        <p class="sr-text">${esc(item.suggested_experiment)}</p></div>` : ''}
      <div class="sr-fields">
        <label><span>回复状态</span><select data-sr-edit="status"${disabled}>
          ${Object.entries(ITEM_STATUSES).map(([key, label]) => `<option value="${key}"${key === values.status ? ' selected' : ''}>${label}</option>`).join('')}
        </select></label>
        <label><span>新增证据备注</span><input type="text" data-sr-edit="evidence_note"${disabled}></label>
        <label class="sr-wide"><span>回复草稿</span><textarea rows="4" data-sr-edit="response_draft"${disabled}></textarea></label>
      </div>
      <div class="sr-toolbar">
        <button type="button" data-sr-action="save-item"${disabled}>保存该条修改</button>
        ${item.linked_task_id ? '<span class="sr-badge sr-pass">✅ 已关联课题任务</span>'
          : `<button type="button" data-sr-action="create-task"${disabled}>＋ 转为课题补实验任务</button>`}
        <button type="button" data-sr-action="send-item-to-studio"${disabled}>✉️ 发送该条到论文精修</button>
        <span class="sr-feedback" role="status">${esc(message)}</span>
      </div>
    </article>`;
  }

  function rebuttalReport(state, record) {
    const items = record.items;
    const needsExperiment = items.filter(item => item.needs_experiment && item.status !== 'done').length;
    const done = items.filter(item => item.status === 'done').length;
    const note = ['deterministic', 'rule_only', 'heuristic'].includes(record.mode) ? '本轮使用规则拆解。' : '';
    const canSend = Boolean(record.markdown.trim() || items.length);
    return `<section class="sr-report" aria-label="逐条回复跟踪">
      <div class="sr-toolbar sr-report-head"><h3>${esc(string(record.title) || 'Rebuttal 记录')}</h3>${copyButton(record, PANELS.reb)}<button type="button" data-sr-action="send-to-studio"${canSend ? '' : ' disabled'}>✉️ 发送到论文精修</button></div>
      <p class="sr-progress">共 ${items.length} 条审稿意见 · 待补实验 ${needsExperiment} · 已定稿 ${done}</p>
      ${degradation(record, note)}
      ${items.map((item, index) => {
        const key = itemKey(record, item);
        return rebuttalCard(item, {...item, ...state.edits.get(key)}, state.reb,
          state.itemFeedback?.key === key ? state.itemFeedback.text : '', index);
      }).join('')}
    </section>`;
  }

  function paintPanel(state, key) {
    if (!isMounted(state)) return;
    const root = active.container.querySelector('#sr-panel-' + key);
    const panel = state[key];
    const record = currentRecord(panel);
    const submit = root.querySelector('[data-sr-submit]');
    submit.disabled = panel.busy || panel.loading;
    submit.textContent = panel.busy === 'submit' ? panel.message : PANELS[key].submit;
    root.querySelector('[data-sr-message]').textContent = panel.message;
    root.querySelector('[data-sr-history]').innerHTML = historyMarkup(panel, PANELS[key])
      + (record ? key === 'check' ? checkReport(record) : rebuttalReport(state, record) : '');
    if (key === 'reb' && record) {
      const cards = root.querySelectorAll('[data-sr-item]');
      record.items.forEach((item, index) => populate(cards[index], '[data-sr-edit]', {...item, ...state.edits.get(itemKey(record, item))}));
    }
  }

  async function load(state, key) {
    const panel = state[key];
    if (panel.loading || panel.busy) return;
    // 同一子面板只允许一个读写请求，旧列表不会覆盖写入回执。
    panel.loading = true;
    panel.readError = '';
    paintPanel(state, key);
    try {
      const data = await request(endpoint(state, key));
      if (!Array.isArray(data.items) || !data.items.every(record => validRecord(record, state, key))
        || new Set(data.items.map(record => record.id)).size !== data.items.length) {
        throw new Error('历史记录数据无法判读');
      }
      panel.records = data.items;
      if (!currentRecord(panel)) panel.selected = panel.records[0]?.id || '';
    } catch (error) {
      panel.readError = error.message;
    } finally {
      panel.loading = false;
      paintPanel(state, key);
    }
  }

  function saveRecord(panel, record, select) {
    const records = panel.records || [];
    panel.records = records.some(row => row.id === record.id)
      ? records.map(row => row.id === record.id ? record : row)
      : [record, ...records];
    if (select) panel.selected = record.id;
  }

  async function submit(state, key, form) {
    const panel = state[key];
    if (panel.busy || panel.loading) return;
    const payload = Object.fromEntries(Array.from(form.querySelectorAll('[data-sr-field]'), field => {
      const name = field.dataset.srField;
      return [name, name === 'use_llm' ? field.checked : field.value];
    }));
    panel.form = payload;
    if (key === 'reb' && !payload.reviewer_comments.trim()) {
      panel.message = '请填写审稿人原始意见。';
      paintPanel(state, key);
      return;
    }
    panel.busy = 'submit';
    panel.message = key === 'check' ? '正在运行投稿自查…' : '正在拆解审稿意见…';
    paintPanel(state, key);
    try {
      const data = await request(endpoint(state, key), 'POST', payload, payload.use_llm ? 180000 : 30000);
      const record = data[PANELS[key].record];
      if (!validRecord(record, state, key)) throw new Error('生成回执无法判读');
      saveRecord(panel, record, true);
      panel.message = key === 'check' ? '自查报告已保存。' : 'Rebuttal 草稿已保存。';
    } catch (error) {
      panel.message = '生成未确认：' + error.message;
    } finally {
      panel.busy = false;
      paintPanel(state, key);
    }
  }

  async function updateItem(state, record, item, card, createTask) {
    const panel = state.reb;
    if (panel.busy || panel.loading || (createTask && item.linked_task_id)) return;
    const key = itemKey(record, item);
    const drafts = Object.fromEntries(Array.from(card.querySelectorAll('[data-sr-edit]'), field => [field.dataset.srEdit, field.value]));
    const changed = Object.fromEntries(ITEM_FIELDS.filter(name => drafts[name] !== string(item[name])).map(name => [name, drafts[name]]));
    state.edits.set(key, changed);
    const url = endpoint(state, 'reb') + '/' + encodeURIComponent(record.id) + '/items/' + encodeURIComponent(item.id);
    const feedback = text => {state.itemFeedback = {key, text};};
    panel.busy = 'item';
    feedback(createTask ? '正在创建课题任务…' : '正在保存该条修改…');
    paintPanel(state, 'reb');
    try {
      const data = createTask ? await request(url + '/create-task', 'POST', {}) : await request(url, 'PATCH', drafts);
      const updated = validRecord(data.rebuttal, state, 'reb') && data.rebuttal.items.find(row => row.id === item.id);
      if (!updated || data.rebuttal.id !== record.id || data.item?.id !== item.id
        || (createTask && (!validId(data.task?.id) || updated.linked_task_id !== data.task.id))
        || (!createTask && (updated.status !== drafts.status ||
          ITEM_FIELDS.some(name => typeof updated[name] !== 'string' || updated[name] !== data.item[name])))) {
        throw new Error('操作回执与当前意见不一致');
      }
      saveRecord(panel, data.rebuttal, false);
      if (!createTask) state.edits.delete(key);
      feedback(createTask ? '已创建补实验任务。' : '该条修改已保存。');
    } catch (error) {
      feedback((createTask ? '创建任务未确认：' : '修改未确认：') + error.message);
      return;
    } finally {
      panel.busy = false;
      paintPanel(state, 'reb');
    }
    if (createTask && isMounted(state)) {
      try {
        await active.onRefresh?.();
      } catch (error) {
        feedback('任务已关联，课题刷新失败：' + error.message);
        paintPanel(state, 'reb');
      }
    }
  }

  function formatItemForStudio(item, values) {
    const reviewer = string(item.reviewer) || 'Reviewer';
    const concern = string(item.concern).trim();
    const draft = string(values.response_draft).trim();
    const evidence = string(values.evidence_note).trim();
    const parts = [`### ${reviewer}${concern ? ' — ' + concern : ''}`];
    if (draft) parts.push(draft);
    if (evidence) parts.push('新增证据：' + evidence);
    return parts.join('\n\n');
  }

  function formatRebuttalForStudio(state, record) {
    const hasEdits = record.items.some(item => {
      const edit = state.edits.get(itemKey(record, item));
      return edit && Object.keys(edit).length > 0;
    });
    if (!hasEdits && record.markdown.trim()) return record.markdown.trim();
    const title = string(record.title).trim();
    const blocks = record.items.map(item => formatItemForStudio(item, {...item, ...state.edits.get(itemKey(record, item))}));
    return [title ? `# ${title}` : '', ...blocks].filter(Boolean).join('\n\n');
  }

  function sendToPaperStudio(state, key, control, insertText, cardFeedback) {
    const text = string(insertText).trim();
    if (!text) return;
    const panel = state[key];
    const show = message => {
      if (cardFeedback) {
        state.itemFeedback = {key: cardFeedback, text: message};
        paintPanel(state, key);
      } else {
        panel.message = message;
        if (isMounted(state)) active.container.querySelector('#sr-panel-' + key).querySelector('[data-sr-message]').textContent = message;
      }
    };
    if (typeof window.PaperStudio?.open !== 'function') {
      show('论文精修工作台暂未就绪。');
      return;
    }
    window.PaperStudio.open({
      trigger: control,
      projectId: state.id,
      section: 'rebuttal',
      insertText: text,
    });
    show('已发送到论文精修（Rebuttal 章节）。');
  }

  async function copy(state, key, record) {
    if (!record.markdown.trim()) return;
    // 复制回执只显示在发起复制的历史记录上。
    const panel = state[key];
    const token = panel.copyToken = Symbol();
    let message;
    try {
      if (window.PaperMatrix?.copyText) await window.PaperMatrix.copyText(record.markdown);
      else await navigator.clipboard.writeText(record.markdown);
      message = '已复制已保存的 Markdown。';
    } catch (error) {
      message = '复制失败：' + error.message;
    }
    if (panel.copyToken === token && currentRecord(panel) === record && !panel.busy) {
      panel.message = message;
      if (isMounted(state)) active.container.querySelector('#sr-panel-' + key).querySelector('[data-sr-message]').textContent = message;
    }
  }

  function bind(container) {
    if (bound.has(container)) return;
    bound.add(container);
    const current = () => active?.container === container && container.isConnected !== false ? active.state : null;
    const remember = event => {
      const state = current();
      const root = event.target.closest('[data-sr-panel]');
      if (!state || !root) return;
      const field = event.target;
      const key = root.dataset.srPanel;
      const panel = state[key];
      const name = field.dataset.srField;
      if (name) panel.form[name] = name === 'use_llm' ? field.checked : field.value;
      if (field.dataset.srEdit) {
        const record = currentRecord(panel);
        const card = field.closest('[data-sr-item]');
        const item = record?.items.find(row => row.id === card?.dataset.srItem);
        if (!item) return;
        const id = itemKey(record, item);
        const draft = state.edits.get(id) || {};
        if (field.value === string(item[field.dataset.srEdit])) delete draft[field.dataset.srEdit];
        else draft[field.dataset.srEdit] = field.value;
        state.edits.set(id, draft);
      }
    };
    container.addEventListener('input', remember);
    container.addEventListener('change', event => {
      remember(event);
      const state = current();
      if (!state || event.target.dataset.srSelect === undefined) return;
      const key = event.target.closest('[data-sr-panel]').dataset.srPanel;
      const panel = state[key];
      if (!panel.records?.some(record => record.id === event.target.value)) return;
      panel.selected = event.target.value;
      if (!panel.busy) panel.message = '';
      paintPanel(state, key);
      const selector = container.querySelector('#sr-panel-' + key).querySelector('[data-sr-select]');
      selector?.focus?.();
    });
    container.addEventListener('submit', event => {
      const key = event.target.dataset.srForm;
      const state = current();
      if (!state || !Object.hasOwn(PANELS, key)) return;
      event.preventDefault();
      return submit(state, key, event.target);
    });
    container.addEventListener('click', event => {
      const state = current();
      if (!state) return;
      const toggle = event.target.closest('[data-sr-switch]');
      if (toggle) {
        state.tab = toggle.dataset.srSwitch;
        return syncPanels(state);
      }
      const control = event.target.closest('[data-sr-action]');
      if (!control || control.disabled) return;
      const key = control.closest('[data-sr-panel]').dataset.srPanel;
      const action = control.dataset.srAction;
      if (action === 'reload') return load(state, key);
      const record = currentRecord(state[key]);
      if (!record) return;
      if (action === 'copy') return copy(state, key, record);
      if (action === 'send-to-studio' && key === 'reb') {
        return sendToPaperStudio(state, key, control, formatRebuttalForStudio(state, record));
      }
      const card = control.closest('[data-sr-item]');
      const item = record.items?.find(row => row.id === card?.dataset.srItem);
      if (item && action === 'send-item-to-studio') {
        const values = {...item, ...state.edits.get(itemKey(record, item))};
        for (const field of card.querySelectorAll('[data-sr-edit]')) values[field.dataset.srEdit] = field.value;
        return sendToPaperStudio(state, key, control, formatItemForStudio(item, values), itemKey(record, item));
      }
      if (item && ['save-item', 'create-task'].includes(action)) {
        return updateItem(state, record, item, card, action === 'create-task');
      }
    });
  }

  function mount(container, project, onRefresh) {
    if (!container || !validId(project?.id)) return;
    let state = projects.get(project.id);
    if (!state) {
      state = {id: project.id, tab: 'check', check: newPanel(), reb: newPanel(), edits: new Map()};
      projects.set(project.id, state);
    }
    if (active?.container === container && active.state === state) {
      active.onRefresh = onRefresh;
      return;
    }
    active = {container, state, onRefresh};
    bind(container);
    container.innerHTML = `<div class="sr-segmented" role="group" aria-label="投稿与 Rebuttal 工作区">
      ${Object.entries(PANELS).map(([key, config]) => `<button type="button" id="sr-toggle-${key}" data-sr-switch="${key}"
        aria-controls="sr-panel-${key}">${config.label}</button>`).join('')}
      </div>${Object.entries(PANELS).map(([key, config]) => panelMarkup(key, config)).join('')}`;
    syncPanels(state);
    return Promise.all(Object.keys(PANELS).map(key => {
      const root = container.querySelector('#sr-panel-' + key);
      const panel = state[key];
      populate(root, '[data-sr-field]', panel.form);
      if (!panel.records && !panel.readError && !panel.loading) return load(state, key);
      paintPanel(state, key);
    }));
  }

  window.ProjectSubmissionRebuttal = {mount};
})();
