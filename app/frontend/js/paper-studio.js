/* 课题手稿、确定性审计和可撤销的红队修订。 */
(function () {
  'use strict';

  const API = '/api/paper-studio/manuscripts';
  const STUDIO_ID = 'paper';
  const DISCLOSURE = '/api/paper-studio/llm-disclosure';
  const ALL_PROJECTS = '*';
  const SECTIONS = new Map([
    ['abstract', 'Abstract'], ['introduction', 'Introduction'], ['related_work', 'Related Work'],
    ['method', 'Method'], ['experiments', 'Experiments'], ['limitations', 'Limitations'],
    ['rebuttal', 'Rebuttal'], ['bibtex', 'BibTeX'],
  ]);
  const TABS = ['audit', 'redteam', 'bib', 'citation-audit'];
  const WORDS = /[\u3400-\u9fff]|(?:(?![\u3400-\u9fff])[\p{L}\p{N}])+(?:[-'’](?:(?![\u3400-\u9fff])[\p{L}\p{N}])+)*/gu;
  const wordCount = value => (value.match(WORDS) || []).length;
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  let session = null;

  function renderDiffHtml(diff) {
    if (typeof diff !== 'string' || !diff) return '';
    let inHunk = false;
    return diff.replace(/\n$/, '').split(/\r?\n/).map(line => {
      let kind = 'context';
      if (line.startsWith('@@')) {
        inHunk = true;
        kind = 'hunk';
      } else if (line.startsWith('+') && (inHunk || !line.startsWith('+++ '))) kind = 'add';
      else if (line.startsWith('-') && (inHunk || !line.startsWith('--- '))) kind = 'del';
      return '<span class="ps-diff-' + kind + '">' + escapeHtml(line) + '</span>';
    }).join('\n');
  }

  function node(tag, content, className) {
    const el = document.createElement(tag);
    el.textContent = content;
    if (className) el.className = className;
    return el;
  }

  function button(label, action) {
    const el = node('button', label);
    el.type = 'button';
    el.addEventListener('click', action);
    return el;
  }

  function option(value, label) {
    const el = node('option', label);
    el.value = value;
    return el;
  }

  function ensureStyles() {
    if (document.getElementById('ra-ps-styles')) return;
    const style = document.createElement('style');
    style.id = 'ra-ps-styles';
    style.textContent = `
      #ra-paper-studio-modal {
        width:min(1440px, 96vw); height:min(900px, 93vh); max-width:none; max-height:none;
        margin:auto; padding:0; overflow:hidden; border:1px solid var(--border); border-radius:13px;
        background:var(--bg); color:var(--fg); font:13px/1.5 system-ui,sans-serif;
      }
      #ra-paper-studio-modal[open] {display:flex; flex-direction:column;}
      #ra-paper-studio-modal::backdrop, #ra-paper-studio-modal dialog::backdrop {background:rgb(0 0 0 / .55);}
      #ra-paper-studio-modal * {box-sizing:border-box;}
      #ra-paper-studio-modal [hidden] {display:none !important;}
      #ra-paper-studio-modal :is(h2,h3,h4,p,pre) {margin:0; overflow-wrap:anywhere;}
      #ra-paper-studio-modal :is(h2,h3,h4) {color:var(--fg-strong); font-weight:620;}
      #ra-paper-studio-modal h2 {font-size:17px;}
      #ra-paper-studio-modal h3 {font-size:14px;}
      #ra-paper-studio-modal h4 {font-size:12px;}
      #ra-paper-studio-modal :is(button,select,input,textarea) {color:var(--fg); font:inherit;}
      #ra-paper-studio-modal :is(button,select,input:not([type="checkbox"]),textarea) {
        border:1px solid var(--border); border-radius:6px; background:var(--bg-input); min-width:0;
      }
      #ra-paper-studio-modal :is(button,select,input:not([type="checkbox"])) {padding:5px 9px; min-height:31px;}
      #ra-paper-studio-modal button {cursor:pointer;}
      #ra-paper-studio-modal button:hover:not(:disabled) {background:var(--bg-hover,var(--bg-input));}
      #ra-paper-studio-modal :disabled {color:var(--fg-dim); cursor:default;}
      #ra-paper-studio-modal :focus-visible {outline:2px solid var(--focus-ring); outline-offset:2px;}
      #ra-paper-studio-modal .ps-primary:not(:disabled) {background:var(--fg-strong); color:var(--bg); font-weight:620;}
      #ra-paper-studio-modal button.ps-primary:hover:not(:disabled) {
        background:var(--fg); color:var(--bg); border-color:var(--fg);
      }
      #ra-paper-studio-modal .ps-header, #ra-paper-studio-modal .ps-row {display:flex; align-items:center; flex-wrap:wrap; gap:7px;}
      #ra-paper-studio-modal .ps-header {
        flex:none; justify-content:space-between; padding:10px 16px;
        border-bottom:1px solid var(--border); background:var(--bg-elevated);
      }
      #ra-paper-studio-modal .ps-stack {display:grid; align-content:start; gap:8px;}
      #ra-paper-studio-modal .ps-grid {
        display:grid; flex:1; min-height:0; grid-template-columns:minmax(178px, .95fr) minmax(0, 2.7fr) minmax(255px, 1.6fr);
      }
      #ra-paper-studio-modal :is(.ps-sidebar,.ps-inspector) {background:var(--bg-elevated); min-width:0; overflow:auto;}
      #ra-paper-studio-modal .ps-sidebar {padding:12px; border-inline-end:1px solid var(--border); align-self:stretch;}
      #ra-paper-studio-modal .ps-inspector {padding:12px; border-inline-start:1px solid var(--border);}
      #ra-paper-studio-modal label.ps-stack {gap:3px;}
      #ra-paper-studio-modal .ps-muted {color:var(--fg-dim); font-size:12px;}
      #ra-paper-studio-modal .ps-muted:empty {display:none;}
      #ra-paper-studio-modal #ps-tree {border-top:1px solid var(--border); margin-top:4px; padding-top:8px; gap:3px;}
      #ra-paper-studio-modal .ps-section {
        display:flex; align-items:center; gap:5px; width:100%; text-align:start;
        background:transparent; border-color:transparent;
      }
      #ra-paper-studio-modal .ps-section:first-child {margin-top:1px;}
      #ra-paper-studio-modal .ps-section[aria-pressed="true"], #ra-paper-studio-modal [aria-selected="true"] {
        background:var(--bg-input); border-color:var(--focus-ring);
      }
      #ra-paper-studio-modal .ps-grow {flex:1; min-width:0;}
      #ra-paper-studio-modal .ps-pill {
        display:inline-block; padding:0 5px; border-radius:10px; font-size:11px; white-space:nowrap;
        background:var(--bg-input); border:1px solid var(--border);
      }
      #ra-paper-studio-modal .ps-issue {color:var(--diff-del-fg); background:var(--diff-del-bg);}
      #ra-paper-studio-modal .ps-center {min-width:0; min-height:0; display:flex; flex-direction:column;}
      #ra-paper-studio-modal .ps-toolbar {display:grid; gap:7px; padding:13px 16px 10px; border-bottom:1px solid var(--border);}
      #ra-paper-studio-modal #ps-editor {
        flex:1; min-height:0; width:100%; padding:18px clamp(16px, 2.6vw, 40px);
        border:0; border-radius:0; background:var(--bg); resize:none;
      }
      #ra-paper-studio-modal #ps-editor:focus-visible {outline-offset:-2px;}
      #ra-paper-studio-modal :is(textarea,pre) {font:13px/1.68 ui-monospace,Menlo,Consolas,monospace; tab-size:4;}
      #ra-paper-studio-modal #ps-bib-editor {width:100%; padding:8px; min-height:180px; resize:vertical;}
      #ra-paper-studio-modal .ps-footer {padding:7px 16px; border-top:1px solid var(--border);}
      #ra-paper-studio-modal .ps-tabs {display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:5px;}
      #ra-paper-studio-modal .ps-tabs button {padding:5px 8px; font-size:12px; white-space:nowrap;}
      #ra-paper-studio-modal .ps-findings, #ra-paper-studio-modal .ps-review-list {
        display:grid; align-content:start; gap:10px;
      }
      #ra-paper-studio-modal .ps-group {border-top:1px solid var(--border); padding-top:8px; gap:5px;}
      #ra-paper-studio-modal .ps-finding {
        display:block; text-align:start; width:100%; overflow-wrap:anywhere;
      }
      #ra-paper-studio-modal .ps-finding :is(strong,span) {display:block;}
      #ra-paper-studio-modal .ps-diff {overflow:auto; max-height:260px; padding:6px 0;}
      #ra-paper-studio-modal .ps-diff span {display:inline-block; min-width:100%; padding-inline:7px;}
      #ra-paper-studio-modal .ps-diff-add {color:var(--diff-add-fg); background:var(--diff-add-bg);}
      #ra-paper-studio-modal .ps-diff-del {color:var(--diff-del-fg); background:var(--diff-del-bg);}
      #ra-paper-studio-modal .ps-diff-hunk {color:var(--fg-strong); background:var(--bg-input);}
      #ra-paper-studio-modal #ps-export-modal {
        width:min(880px, 90vw); max-height:84vh; padding:15px;
        color:var(--fg); background:var(--bg-elevated); border:1px solid var(--border); border-radius:10px;
      }
      #ra-paper-studio-modal #ps-export-modal pre {max-height:32vh; overflow:auto; border:1px solid var(--border); padding:8px;}
      @media (max-width:860px) {
        #ra-paper-studio-modal .ps-grid {grid-template-columns:minmax(145px, 1fr) minmax(0, 3fr); overflow:auto;}
        #ra-paper-studio-modal .ps-inspector {grid-column:1 / -1; border-top:1px solid var(--border);}
        #ra-paper-studio-modal .ps-center {min-height:52vh;}
      }
      @media (max-width:540px) {
        #ra-paper-studio-modal .ps-grid {display:block;}
        #ra-paper-studio-modal #ps-tree {grid-template-columns:repeat(2,minmax(0,1fr));}
        #ra-paper-studio-modal .ps-center {border-top:1px solid var(--border);}
      }
      @container studio-canvas (max-width:860px) {
        #ra-paper-studio-modal .ps-grid {grid-template-columns:minmax(145px, 1fr) minmax(0, 3fr); overflow:auto;}
        #ra-paper-studio-modal .ps-inspector {grid-column:1 / -1; border-top:1px solid var(--border);}
        #ra-paper-studio-modal .ps-center {min-height:52vh;}
      }
      @container studio-canvas (max-width:540px) {
        #ra-paper-studio-modal .ps-grid {display:block;}
        #ra-paper-studio-modal #ps-tree {grid-template-columns:repeat(2,minmax(0,1fr));}
        #ra-paper-studio-modal .ps-center {border-top:1px solid var(--border);}
      }
    `;
    document.head.appendChild(style);
  }

  const markup = `
    <header class="ps-header">
      <h2 id="ps-title">论文精修与红队工作台</h2>
      <div class="ps-row">
        <button id="ps-open-submission" type="button" data-action="open-submission">🛡️ 投稿与 Rebuttal</button>
        <button id="ps-close" type="button" autofocus>关闭</button>
      </div>
    </header>
    <div class="ps-grid">
      <aside class="ps-sidebar ps-stack" aria-label="手稿与章节">
        <label class="ps-stack">科研课题 <select id="ps-project"></select></label>
        <label class="ps-stack">手稿 <select id="ps-manuscript"></select></label>
        <button id="ps-new" type="button">+ 新建手稿</button>
        <button id="ps-delete" type="button">删除手稿</button>
        <form id="ps-create" class="ps-stack" hidden>
          <label class="ps-stack">标题 <input id="ps-new-title" required maxlength="300"></label>
          <label class="ps-stack">投稿会议或期刊 <input id="ps-new-venue" maxlength="120"></label>
          <div class="ps-row">
            <button id="ps-create-submit" type="submit" class="ps-primary">创建</button>
            <button id="ps-create-cancel" type="button">取消</button>
          </div>
        </form>
        <nav id="ps-tree" class="ps-stack" aria-label="章节"></nav>
      </aside>
      <section class="ps-center" aria-labelledby="ps-section-title">
        <div class="ps-toolbar">
          <div class="ps-row">
            <h3 id="ps-manuscript-title" class="ps-grow">请选择手稿</h3>
            <span id="ps-revision" class="ps-pill" hidden></span>
          </div>
          <p id="ps-venue" class="ps-muted"></p>
          <div class="ps-row">
            <h3 id="ps-section-title" class="ps-grow">Abstract</h3>
            <button id="ps-open-figure-studio" type="button" data-action="open-figure-studio" aria-haspopup="dialog">📊 论文配图顾问</button>
            <button id="ps-save" type="button" class="ps-primary">💾 保存</button>
            <button id="ps-undo" type="button">↩ 撤销上次采纳</button>
            <button id="ps-export" type="button">📦 导出 .tex / .bib</button>
          </div>
          <div class="ps-row">
            <p id="ps-note" class="ps-muted" role="status"></p>
            <button id="ps-reload" type="button" hidden>重新加载</button>
          </div>
        </div>
        <textarea id="ps-editor" aria-labelledby="ps-section-title" spellcheck="false"
          placeholder="在这里编写 Markdown 或 LaTeX"></textarea>
        <footer class="ps-row ps-footer">
          <span id="ps-count" class="ps-muted"></span>
          <span id="ps-dirty" class="ps-muted"></span>
        </footer>
      </section>
      <aside class="ps-inspector ps-stack" aria-label="论文检查">
        <div class="ps-tabs" role="tablist" aria-label="论文检查">
          <button id="ps-tab-audit" type="button" role="tab" aria-controls="ps-panel-audit">🔍 实时审计</button>
          <button id="ps-tab-redteam" type="button" role="tab" aria-controls="ps-panel-redteam">🥊 审稿红队</button>
          <button id="ps-tab-bib" type="button" role="tab" aria-controls="ps-panel-bib">📚 BibTeX</button>
          <button id="ps-tab-citation-audit" type="button" role="tab" aria-controls="ps-panel-citation-audit">🔎 引用核查</button>
        </div>
        <section id="ps-panel-audit" class="ps-stack" role="tabpanel" aria-labelledby="ps-tab-audit">
          <div class="ps-row">
            <button id="ps-audit-refresh" type="button">刷新审计</button>
            <p id="ps-audit-note" role="status" class="ps-muted"></p>
          </div>
          <div id="ps-findings" class="ps-findings"></div>
        </section>
        <section id="ps-panel-redteam" class="ps-stack" role="tabpanel" aria-labelledby="ps-tab-redteam" hidden>
          <label class="ps-stack">审稿视角
            <select id="ps-persona">
              <option value="strict_geometry">严格方法/几何</option>
              <option value="benchmark_auditor" selected>基准防作弊审计</option>
              <option value="method_novelty">创新性与撞车审查</option>
            </select>
          </label>
          <label><input type="checkbox" id="ps-use-llm" aria-describedby="ps-disclosure-note"> 使用模型（默认使用本地规则）</label>
          <div id="ps-disclosure" class="ps-stack" hidden>
            <p id="ps-disclosure-note" class="ps-muted" role="status"></p>
            <label id="ps-remote-llm-label" hidden><input id="ps-allow-remote-llm" type="checkbox"> 同意将本节未发表正文发给当前远端模型</label>
            <label id="ps-remote-relay-label" hidden><input id="ps-allow-remote-relay" type="checkbox"> 同意将本节未发表正文发给远端接力提供方</label>
          </div>
          <div class="ps-row">
            <button id="ps-redteam" type="button">发起红队批注</button>
            <span id="ps-mode" class="ps-pill" hidden></span>
          </div>
          <p id="ps-review-note" class="ps-muted" role="status"></p>
          <div id="ps-reviews" class="ps-review-list"></div>
        </section>
        <section id="ps-panel-bib" class="ps-stack" role="tabpanel" aria-labelledby="ps-tab-bib" hidden>
          <label class="ps-stack">参考文献条目 <textarea id="ps-bib-editor" spellcheck="false"></textarea></label>
          <div id="ps-bib-keys" class="ps-stack"></div>
        </section>
        <section id="ps-panel-citation-audit" class="ps-stack" role="tabpanel" aria-labelledby="ps-tab-citation-audit" hidden>
          <div id="ps-latex-audit-host" class="ps-stack"></div>
        </section>
      </aside>
    </div>
    <dialog id="ps-export-modal" role="dialog" aria-modal="true" aria-labelledby="ps-export-title">
      <div class="ps-stack">
        <div class="ps-row">
          <h3 id="ps-export-title" class="ps-grow">LaTeX 工程预览</h3>
          <button id="ps-zip" type="button" class="ps-primary">下载 ZIP</button>
          <button id="ps-export-close" type="button">关闭预览</button>
        </div>
        <label class="ps-stack">导出模式
          <select id="ps-export-mode">
            <option value="safe" selected>安全导出 TeX/BibTeX</option>
            <option value="raw">原样导出 TeX/BibTeX（仅限完全信任的手稿内容）</option>
          </select>
        </label>
        <div class="ps-row">
          <button id="ps-export-refresh" type="button">刷新预览</button>
          <p id="ps-export-note" class="ps-muted" role="status"></p>
        </div>
        <h4>main.tex</h4><pre id="ps-main-tex" tabindex="0"></pre>
        <h4>references.bib</h4><pre id="ps-references-bib" tabindex="0"></pre>
      </div>
    </dialog>`;

  async function request(url, signal, method = 'GET', body) {
    const init = {signal, method, cache: 'no-store'};
    if (body !== undefined) {
      init.headers = {'Content-Type': 'application/json'};
      init.body = JSON.stringify(body);
    }
    const response = await fetch(url, init);
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || (data.status && data.status !== 'ok')) {
      const detail = typeof data?.detail === 'string' ? data.detail : '请求未能完成（HTTP ' + response.status + '）';
      throw Object.assign(new Error(detail), {status: response.status});
    }
    return data;
  }

  function open(context = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, context)) return;
    if (session) {
      if (!session.embedded) {
        session.applyContext?.(context);
        return session.closeButton.focus();
      }
      session.close({switching: true, hostClosing: true});
    }
    ensureStyles();
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const trigger = embedded ? context.trigger || document.activeElement : document.activeElement;
    const dialog = document.createElement(embedded ? 'section' : 'dialog');
    dialog.id = 'ra-paper-studio-modal';
    if (!embedded) {
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
    }
    dialog.setAttribute('aria-labelledby', 'ps-title');
    dialog.innerHTML = markup;
    if (!embedded) document.body.appendChild(dialog);

    const el = id => dialog.querySelector('#ps-' + id);
    const closeButton = el('close');
    const figureButton = el('open-figure-studio');
    if (embedded) figureButton.removeAttribute('aria-haspopup');
    const projectPicker = el('project');
    const manuscriptPicker = el('manuscript');
    const createForm = el('create');
    const editor = el('editor');
    const bibEditor = el('bib-editor');
    const exportModal = el('export-modal');
    let initialProject = typeof context.projectId === 'string' && context.projectId ? context.projectId : ALL_PROJECTS;
    let activeTitle = '';
    if (context.projectId === undefined) {
      const activeId = window.ProjectContext?.getActiveId?.();
      if (typeof activeId === 'string' && activeId) initialProject = activeId;
      activeTitle = window.ProjectContext?.getActiveProject?.()?.title || '';
    }
    const projectNames = new Map(initialProject === ALL_PROJECTS
      ? [] : [[initialProject, context.projectTitle || activeTitle || initialProject]]);
    const tasks = new Map();
    const tree = new Map();
    const owner = {dialog, embedded, closeButton, close: dismiss};
    session = owner;
    const initialSection = typeof context.section === 'string' && SECTIONS.has(context.section) ? context.section : 'abstract';
    let project = initialProject, selected = initialSection, tab = 'audit';
    let pendingInsert = typeof context.insertText === 'string' && context.insertText.trim()
      ? {section: initialSection, text: context.insertText} : null;
    let rows = [], manuscript = null, draft = null, draftRevision, audit = null, review = null;
    let busy = false, loading = false, conflicted = false, composing = false, closeAfterWrite = false;
    let disclosure = null, disclosureError = '', preview = null;
    let auditTimer, suspended = false, pausedAudit = false, pausedProjects = false, pausedDisclosure = false, pendingLoad;

    const url = (suffix = '') => API + '/' + encodeURIComponent(manuscript.id) + suffix;
    const value = section => section === 'bibtex' ? draft?.bibtex || '' : draft?.sections[section] || '';
    const patch = () => {
      if (!draft) return {};
      const sections = Object.fromEntries(Object.entries(draft.sections)
        .filter(([section, text]) => text !== manuscript.sections[section]));
      return {
        ...(Object.keys(sections).length ? {sections} : {}),
        ...(draft.bibtex !== manuscript.bibtex ? {bibtex: draft.bibtex} : {}),
      };
    };
    const isDirty = () => Boolean(Object.keys(patch()).length);
    const discard = () => !isDirty() || window.confirm('舍弃尚未保存的手稿修改？');
    const note = message => { el('note').textContent = message; };

    function abort(slot) {
      tasks.get(slot)?.abort();
      tasks.delete(slot);
    }

    function start(slot) {
      abort(slot);
      const controller = new AbortController();
      tasks.set(slot, controller);
      return {
        signal: controller.signal,
        current: () => session === owner && tasks.get(slot) === controller && !controller.signal.aborted,
        finish: () => { if (tasks.get(slot) === controller) tasks.delete(slot); },
      };
    }

    function clearPendingAudit() {
      clearTimeout(auditTimer);
      auditTimer = undefined;
      abort('audit');
    }

    function onSuspend() {
      suspended = true;
      composing = false;
      if (exportModal.open) closePreview(false);
      pausedAudit ||= auditTimer !== undefined || tasks.has('audit');
      pausedProjects ||= tasks.has('projects');
      pausedDisclosure ||= tasks.has('disclosure');
      clearPendingAudit();
      for (const slot of tasks.keys()) if (slot !== 'write') abort(slot);
      loading = false;
      updateControls();
    }

    function insertTextIntoSection(snippet, targetSection = selected, message = '已插入草稿内容，记得保存手稿') {
      const sec = SECTIONS.has(targetSection) ? targetSection : selected;
      if (typeof snippet !== 'string' || !snippet.trim() || !draft || busy || loading) return false;
      if (selected !== sec) {
        selected = sec;
        clearReview();
        renderEditor();
      }
      const text = value(sec);
      const appended = text ? text + '\n\n' + snippet : snippet;
      if (sec === 'bibtex') {
        bibEditor.value = appended;
        if (selected === 'bibtex') editor.value = appended;
      } else {
        editor.value = appended;
      }
      changeText(sec, appended);
      note(message);
      return true;
    }

    function applyContext(options) {
      if (!options || typeof options !== 'object') return false;
      if (typeof options.insertLatex === 'string') {
        insertLatex(options.insertLatex, options.section ?? selected);
        return true;
      }
      const targetSec = typeof options.section === 'string' && SECTIONS.has(options.section) ? options.section : selected;
      if (typeof options.insertText === 'string' && options.insertText.trim()) {
        if (draft && !busy && !loading) {
          insertTextIntoSection(options.insertText, targetSec);
        } else {
          selected = targetSec;
          pendingInsert = {section: targetSec, text: options.insertText};
          renderEditor();
        }
        return true;
      }
      if (typeof options.section === 'string' && SECTIONS.has(options.section)) {
        if (manuscript && !busy && !loading) navigate(options.section);
        else {
          selected = options.section;
          renderEditor();
        }
        return true;
      }
      return false;
    }
    owner.applyContext = applyContext;

    function onResume(options) {
      const wasSuspended = suspended;
      suspended = false;
      if (wasSuspended) {
        if (pendingLoad) void load(pendingLoad);
        if (pausedProjects) void loadProjects();
        if (pausedDisclosure) void loadDisclosure();
      }
      const needsAudit = pausedAudit;
      pausedProjects = pausedDisclosure = pausedAudit = false;
      if (applyContext(options)) return;
      if (needsAudit && manuscript) void runAudit();
    }

    function insertLatex(snippet, section) {
      if (!snippet.trim() || !draft || section === 'bibtex' || busy || loading ||
          !SECTIONS.has(section)) throw new Error('当前章节无法插入配图代码。');
      const text = section === selected ? editor.value : value(section);
      const appended = text ? text + '\n\n' + snippet : snippet;
      if (section === selected) editor.value = appended;
      changeText(section, appended);
      note('已插入配图 LaTeX 代码块，记得保存手稿');
    }

    function dismiss(opts = {}) {
      if (session !== owner) return;
      const hostClosing = embedded && (opts?.hostClosing || opts?.switching);
      if (!hostClosing && busy) {
        closeAfterWrite = true;
        note('正在写入，完成后将关闭…');
        return;
      }
      if (!hostClosing && !discard()) return;
      session = null;
      window.removeEventListener?.('ra:project-changed', onProjectChanged);
      clearTimeout(auditTimer);
      for (const controller of tasks.values()) controller.abort();
      tasks.clear();
      if (exportModal.open) exportModal.close();
      if (embedded) window.StudioHost.unmount(dialog, {restoreView: !opts?.switching});
      else {
        dialog.close();
        dialog.remove();
        if (!opts?.switching && trigger?.isConnected) trigger.focus();
      }
    }

    function currentLatexSource() {
      if (!draft) return {tex: '', bib: ''};
      const parts = [];
      for (const [key, label] of SECTIONS) {
        if (key === 'bibtex') continue;
        const body = (draft.sections?.[key] || '').trim();
        if (!body) continue;
        parts.push('\\section{' + label + '}\n' + body);
      }
      return {tex: parts.join('\n\n'), bib: draft.bibtex || ''};
    }

    function mountCitationAudit() {
      const host = el('latex-audit-host');
      if (!host) return;
      if (typeof window.LatexAudit?.mount === 'function') {
        if (host.dataset.auditFallback) {
          host.textContent = '';
          delete host.dataset.auditFallback;
        }
        window.LatexAudit.mount(host, {getSource: currentLatexSource});
      } else if (!host.dataset.auditMounted) {
        host.dataset.auditFallback = 'true';
        host.textContent = '';
        host.appendChild(node('p', '引用核查模块暂未加载。', 'ps-muted'));
      }
    }

    function showTab(next, focus = false) {
      tab = next;
      for (const key of TABS) {
        const active = key === tab;
        el('tab-' + key).setAttribute('aria-selected', String(active));
        el('tab-' + key).tabIndex = active ? 0 : -1;
        el('panel-' + key).hidden = !active;
      }
      if (tab === 'citation-audit') mountCitationAudit();
      if (focus) el('tab-' + tab).focus();
    }

    function renderProjects() {
      projectPicker.textContent = '';
      projectPicker.appendChild(option(ALL_PROJECTS, '全部课题'));
      projectPicker.appendChild(option('', '未关联课题'));
      for (const [id, name] of projectNames) projectPicker.appendChild(option(id, name));
      projectPicker.value = project;
    }

    function renderManuscripts() {
      manuscriptPicker.textContent = '';
      manuscriptPicker.appendChild(option('', loading ? '正在加载…' : '请选择手稿'));
      for (const row of rows) {
        const name = project === ALL_PROJECTS && row.project_id ?
          row.title + ' · ' + (projectNames.get(row.project_id) || row.project_id) : row.title;
        manuscriptPicker.appendChild(option(row.id, name || '未命名手稿'));
      }
      manuscriptPicker.value = manuscript?.id || '';
    }

    function resetConsent() {
      el('allow-remote-llm').checked = false;
      el('allow-remote-relay').checked = false;
    }

    function modelAllowed() {
      return !el('use-llm').checked || Boolean(disclosure && (
        disclosure.available === false ||
        ((!disclosure.is_remote || el('allow-remote-llm').checked) &&
         (!disclosure.relay_may_escalate_remote || el('allow-remote-relay').checked))
      ));
    }

    function renderDisclosure(locked) {
      const enabled = el('use-llm').checked;
      el('disclosure').hidden = !enabled;
      const available = disclosure && disclosure.available !== false;
      el('remote-llm-label').hidden = !available || !disclosure.is_remote;
      el('remote-relay-label').hidden = !available || !disclosure.relay_may_escalate_remote;
      el('allow-remote-llm').disabled = locked || el('remote-llm-label').hidden;
      el('allow-remote-relay').disabled = locked || el('remote-relay-label').hidden;
      if (!enabled) return;
      const scope = '发送范围为当前所选章节正文（' + SECTIONS.get(selected) + '）。';
      if (!disclosure) {
        el('disclosure-note').textContent = scope + (disclosureError || '正在读取模型提供方…');
        return;
      }
      const label = [disclosure.provider, disclosure.model].filter(Boolean).join(' · ') || '未配置';
      const target = disclosure.is_remote ? '远端' : '本机';
      const relay = disclosure.relay_may_escalate_remote ?
        '。可能接力至远端提供方' + (disclosure.relay_providers?.length ? '（' + disclosure.relay_providers.join('、') + '）' : '') : '';
      const status = available ? '' : '。模型不可用，本次使用本地规则';
      el('disclosure-note').textContent = scope + '当前提供方为 ' + label + '（' + target + '）' + relay + status + '。';
    }

    async function loadDisclosure() {
      disclosure = null;
      disclosureError = '';
      resetConsent();
      abort('disclosure');
      updateControls();
      if (!el('use-llm').checked) return;
      const task = start('disclosure');
      try {
        const data = await request(DISCLOSURE, task.signal);
        if (!task.current()) return;
        const info = data.llm_disclosure;
        if (!info?.disclosure_id || typeof info.is_remote !== 'boolean' ||
            typeof info.relay_may_escalate_remote !== 'boolean') throw new Error('模型信息不完整');
        disclosure = info;
      } catch {
        if (task.current()) disclosureError = '模型信息读取失败，请重新勾选「使用模型」重试。';
      } finally {
        if (task.current()) updateControls();
        task.finish();
      }
    }

    function updateControls() {
      const dirty = isDirty();
      const locked = busy || loading;
      const has = Boolean(manuscript);
      projectPicker.disabled = locked;
      manuscriptPicker.disabled = locked || !rows.length;
      editor.disabled = bibEditor.disabled = !has || locked;
      el('new').disabled = locked;
      el('create-submit').disabled = el('create-cancel').disabled = locked;
      el('new-title').disabled = el('new-venue').disabled = locked;
      el('save').disabled = !has || locked || !dirty || conflicted;
      el('undo').disabled = !has || locked || dirty || conflicted || !manuscript.undo_stack?.length;
      el('delete').disabled = !has || locked || conflicted;
      el('export').disabled = !has || locked || dirty || conflicted || tasks.has('export');
      el('audit-refresh').disabled = !has || locked;
      const reviewing = locked || tasks.has('review');
      el('redteam').disabled = !has || reviewing || dirty || conflicted || selected === 'bibtex' || !modelAllowed();
      el('persona').disabled = el('use-llm').disabled = reviewing;
      renderDisclosure(reviewing);
      el('reload').disabled = locked;
      el('dirty').textContent = dirty ? '未保存' : has ? '已保存' : '';
      if (!review && !tasks.has('review')) {
        el('review-note').textContent = dirty ? '保存草稿后可审阅和采纳修订。' :
          selected === 'bibtex' ? '请选择正文小节。' : '';
      }
      el('count').textContent = has ? wordCount(value(selected)) + ' 词 · ' + Array.from(value(selected)).length + ' 字符' : '';
      for (const [section, item] of tree) {
        const count = audit?.section_summary?.[section]?.issue_count || 0;
        item.button.disabled = !has || locked;
        item.button.setAttribute('aria-pressed', String(section === selected));
        item.words.textContent = has ? String(wordCount(value(section))) : '';
        item.issues.textContent = String(count);
        item.issues.hidden = count === 0;
        item.issues.setAttribute('aria-label', count + ' 项审计发现');
      }
    }

    function renderEditor() {
      el('manuscript-title').textContent = manuscript ? manuscript.title || '未命名手稿' : '请选择手稿';
      el('venue').textContent = manuscript?.venue || '';
      el('revision').textContent = manuscript ? 'v' + manuscript.revision : '';
      el('revision').hidden = !manuscript;
      el('section-title').textContent = SECTIONS.get(selected);
      editor.value = value(selected);
      bibEditor.value = value('bibtex');
      updateControls();
    }

    function clearReview() {
      abort('review');
      resetConsent();
      review = null;
      renderReview();
    }

    function navigate(section, finding) {
      if (!manuscript || !SECTIONS.has(section) || busy || loading) return;
      if (selected !== section) {
        selected = section;
        clearReview();
        renderEditor();
      }
      editor.focus();
      if (!finding) return;
      const text = editor.value;
      const start = finding.line ? text.split('\n').slice(0, finding.line - 1).join('\n').length +
        (finding.line > 1 ? 1 : 0) : 0;
      const at = finding.snippet ? text.indexOf(finding.snippet, start) : -1;
      editor.setSelectionRange?.(at < 0 ? start : at, at < 0 ? start : at + finding.snippet.length);
    }

    function renderAudit() {
      const host = el('findings');
      const keys = el('bib-keys');
      host.textContent = '';
      keys.textContent = '';
      if (!audit) return;
      const cites = audit.citations;
      const groups = [
        ['引用与 BibTeX', [
          ...cites.missing_occurrences.map(item => ({...item, label: '未定义：' + item.keys.join(', ')})),
          ...cites.duplicate_keys.map(key => ({section: 'bibtex', label: '重复键：' + key})),
        ]],
        ['待实测与占位符', audit.placeholders.map(item => ({...item, label: item.marker}))],
        ['跨章节数值冲突', audit.numerical_consistency.flatMap(conflict => conflict.occurrences.map(item => ({
          ...item, label: conflict.metric + ' = ' + item.value,
        })))],
        ['缺少证据的强断言', audit.unsupported_claims.map(item => ({...item, label: item.phrase}))],
      ];
      for (const [title, items] of groups) {
        const group = node('section', '', 'ps-group ps-stack');
        group.appendChild(node('h4', title + ' · ' + items.length));
        for (const item of items) {
          const link = button('', () => navigate(item.section, item));
          link.className = 'ps-finding';
          link.appendChild(node('strong', item.label));
          const location = SECTIONS.get(item.section) + (item.line ? ' · 第 ' + item.line + ' 行' : '');
          link.appendChild(node('span', location, 'ps-muted'));
          if (item.snippet) link.appendChild(node('span', item.snippet));
          group.appendChild(link);
        }
        host.appendChild(group);
      }
      for (const [label, values, warning] of [
        ['已定义', cites.defined_keys, false], ['缺失', cites.missing_keys, true], ['重复', cites.duplicate_keys, true],
      ]) {
        const list = node('div', '', 'ps-row');
        list.appendChild(node('strong', label + ' · ' + values.length));
        for (const key of values) list.appendChild(node('span', key, 'ps-pill' + (warning ? ' ps-issue' : '')));
        keys.appendChild(list);
      }
    }

    async function runAudit() {
      if (!manuscript) return;
      if (suspended) {
        pausedAudit = true;
        return;
      }
      clearPendingAudit();
      const task = start('audit');
      el('audit-note').textContent = '正在审计…';
      try {
        const result = await request(url('/audit'), task.signal, 'POST', draft);
        if (!task.current()) return;
        audit = result.audit;
        renderAudit();
        el('audit-note').textContent = '审计已更新';
        updateControls();
      } catch (error) {
        if (task.current()) el('audit-note').textContent = error.message;
      } finally {
        task.finish();
      }
    }

    function showAudit(result) {
      clearPendingAudit();
      audit = result || null;
      renderAudit();
      el('audit-note').textContent = audit ? '审计已更新' : '';
    }

    function showManuscript(row) {
      manuscript = row;
      draftRevision = row?.revision;
      if (row) {
        draft = {sections: {...row.sections}, bibtex: row.bibtex};
        rows = [row, ...rows.filter(item => item.id !== row.id)];
      } else {
        draft = null;
      }
      renderManuscripts();
      renderEditor();
    }

    async function load({refreshList = false, id = ''} = {}) {
      pendingLoad = {refreshList, id};
      const task = start('load');
      abort('export');
      clearReview();
      showAudit(null);
      loading = true;
      conflicted = false;
      el('reload').hidden = true;
      showManuscript(null);
      note('正在加载…');
      try {
        if (refreshList) {
          const suffix = project === ALL_PROJECTS ? '' : '?project_id=' + encodeURIComponent(project);
          const data = await request(API + suffix, task.signal);
          if (!task.current()) return;
          rows = data.manuscripts;
          for (const row of rows) {
            if (row.project_id && !projectNames.has(row.project_id)) projectNames.set(row.project_id, row.project_id);
          }
          renderProjects();
          id = rows.some(row => row.id === id) ? id : rows[0]?.id;
        }
        const detail = id ? await request(API + '/' + encodeURIComponent(id), task.signal) : null;
        if (!task.current()) return;
        showManuscript(detail?.manuscript ?? null);
        note(manuscript ? '' : '此课题范围内暂无手稿。');
        if (manuscript) void runAudit();
      } catch (error) {
        if (!task.current()) return;
        if (refreshList) rows = [];
        renderManuscripts();
        note(error.message);
        el('reload').hidden = false;
      } finally {
        if (task.current()) {
          pendingLoad = null;
          loading = false;
          renderManuscripts();
          updateControls();
          if (pendingInsert && draft) {
            const next = pendingInsert;
            pendingInsert = null;
            insertTextIntoSection(next.text, next.section);
          }
        }
        task.finish();
      }
    }

    async function loadProjects() {
      const task = start('projects');
      try {
        const data = await request('/api/research-projects', task.signal);
        if (!task.current()) return;
        for (const row of data.projects) projectNames.set(row.id, row.title || row.id);
        renderProjects();
        renderManuscripts();
      } catch {
        // 手稿库可独立使用，课题名称不可用时保留已有的课题 ID。
      } finally {
        task.finish();
      }
    }

    function markConflict(message) {
      conflicted = true;
      clearReview();
      note(message + (isDirty() ? '。重新加载会舍弃未保存的修改。' : '。请重新加载手稿。'));
      el('reload').hidden = false;
    }

    async function write(endpoint, method, data, success, callback) {
      if (busy || loading) return;
      busy = true;
      abort('export');
      const task = start('write');
      updateControls();
      renderReview();
      note('正在写入…');
      let committed = false;
      try {
        const result = await request(endpoint, task.signal, method, data);
        if (!task.current()) return;
        committed = true;
        clearReview();
        if (result.deleted) {
          rows = rows.filter(row => row.id !== result.deleted);
          selected = 'abstract';
        }
        showManuscript(result.manuscript ?? null);
        showAudit(result.audit);
        callback?.();
        if (!closeAfterWrite) {
          note(success);
          if (!result.audit) void runAudit();
        }
      } catch (error) {
        if (!task.current()) return;
        if (error.status === 409) markConflict(error.message);
        else note(error.message);
      } finally {
        const closeNow = task.current() && closeAfterWrite && committed;
        if (task.current()) {
          busy = false;
          closeAfterWrite = false;
          updateControls();
          renderReview();
          if (pendingInsert && draft && !closeNow) {
            const next = pendingInsert;
            pendingInsert = null;
            insertTextIntoSection(next.text, next.section);
          }
        }
        task.finish();
        if (closeNow) dismiss();
      }
    }

    function changeText(section, text) {
      if (!draft || busy || loading || text === value(section)) return;
      if (section === 'bibtex') {
        draft.bibtex = text;
        if (selected === 'bibtex' && editor.value !== text) editor.value = text;
        if (bibEditor.value !== text) bibEditor.value = text;
      } else {
        draft.sections[section] = text;
      }
      clearReview();
      abort('export');
      clearPendingAudit();
      el('audit-note').textContent = '等待审计…';
      auditTimer = setTimeout(runAudit, 280);
      updateControls();
    }

    function renderReview() {
      const host = el('reviews');
      const mode = el('mode');
      host.textContent = '';
      mode.hidden = !review;
      if (!review) return;
      mode.textContent = review.mode === 'llm' ? '模型生成' : '本地确定性规则';
      el('review-note').textContent = review.critiques.length ? '' : '当前章节没有待采纳的批注。';
      const receipt = review;
      for (const critique of receipt.critiques) {
        const card = node('article', '', 'ps-group ps-stack');
        card.appendChild(node('p', critique.reason));
        const diff = node('pre', '', 'ps-diff');
        diff.tabIndex = 0;
        diff.setAttribute('aria-label', '修订差异');
        diff.innerHTML = renderDiffHtml(critique.diff_text);
        card.appendChild(diff);
        const actions = node('div', '', 'ps-row');
        const apply = button('✅ 一键采纳', () => {
          if (review !== receipt || !receipt.critiques.includes(critique) || busy || isDirty() ||
              conflicted || receipt.revision !== manuscript.revision) return;
          return write(url('/apply-diff'), 'POST', {
            section: selected, target_excerpt: critique.target_excerpt,
            proposed_replacement: critique.proposed_replacement, reason: critique.reason,
            expected_revision: receipt.revision,
          }, '已采纳修订，审计已更新。');
        });
        apply.className = 'ps-primary';
        apply.disabled = busy || isDirty() || conflicted;
        const ignore = button('忽略', () => {
          if (review !== receipt || busy) return;
          review.critiques = review.critiques.filter(item => item !== critique);
          renderReview();
          el('redteam').focus();
        });
        ignore.disabled = busy;
        actions.appendChild(apply);
        actions.appendChild(ignore);
        card.appendChild(actions);
        host.appendChild(card);
      }
    }

    async function runReview() {
      if (el('redteam').disabled || !modelAllowed()) return;
      const body = {section: selected, reviewer_persona: el('persona').value,
        use_llm: el('use-llm').checked, expected_revision: manuscript.revision};
      if (body.use_llm) Object.assign(body, {
        disclosure_id: disclosure.disclosure_id,
        allow_remote_llm: !el('remote-llm-label').hidden && el('allow-remote-llm').checked,
        allow_remote_relay: !el('remote-relay-label').hidden && el('allow-remote-relay').checked,
      });
      clearReview();
      const task = start('review');
      updateControls();
      el('review-note').textContent = '正在审阅当前章节…';
      try {
        const result = await request(url('/redteam'), task.signal, 'POST', body);
        if (!task.current()) return;
        if (result.revision !== manuscript.revision) {
          markConflict('审阅期间手稿版本已更新');
          return;
        }
        review = result;
        renderReview();
      } catch (error) {
        if (task.current()) {
          if (error.status === 409) markConflict(error.message);
          else {
            el('review-note').textContent = error.message;
            if (body.use_llm && [403, 412].includes(error.status)) await loadDisclosure();
          }
        }
      } finally {
        if (task.current()) {
          task.finish();
          const message = el('review-note').textContent;
          updateControls();
          el('review-note').textContent = message;
        } else if (session === owner) updateControls();
      }
    }

    function previewExport() {
      if (el('export').disabled) return;
      el('export-mode').value = 'safe';
      exportModal.showModal();
      el('export-close').focus();
      return refreshPreview();
    }

    function updateExportControls() {
      el('zip').disabled = !preview || tasks.has('download');
      el('export-refresh').disabled = tasks.has('export');
    }

    async function refreshPreview() {
      if (!exportModal.open) return;
      abort('download');
      const task = start('export');
      const mode = el('export-mode').value === 'raw' ? 'raw' : 'safe';
      preview = null;
      el('main-tex').textContent = el('references-bib').textContent = '';
      el('export-note').textContent = '正在生成预览…';
      updateExportControls();
      updateControls();
      try {
        const data = await request(url('/export?format=json&mode=' + mode), task.signal);
        if (!task.current()) return;
        if (data.mode !== mode || !Number.isSafeInteger(data.revision) || data.revision < 1) {
          throw new Error('导出回执缺少有效的版本或模式。');
        }
        preview = {mode: data.mode, revision: data.revision, filename: data.filename_stem + '.zip'};
        el('main-tex').textContent = data.main_tex;
        el('references-bib').textContent = data.references_bib;
        el('export-note').textContent = '预览版本 v' + data.revision;
      } catch (error) {
        if (task.current()) el('export-note').textContent = error.message;
      } finally {
        if (task.current()) {
          task.finish();
          updateExportControls();
          updateControls();
        }
      }
    }

    async function downloadZip() {
      if (!exportModal.open || el('zip').disabled || !preview) return;
      const receipt = preview;
      const task = start('download');
      updateExportControls();
      try {
        const endpoint = url('/export?format=zip&mode=' + receipt.mode + '&expected_revision=' + receipt.revision);
        const response = await fetch(endpoint, {method: 'GET', signal: task.signal, cache: 'no-store'});
        if (!task.current()) return;
        if (response.status === 409) {
          preview = null;
          el('export-note').textContent = '手稿已更新，请重新刷新预览后再下载。';
          return;
        }
        if (!response.ok) throw new Error('ZIP 下载失败（HTTP ' + response.status + '）。');
        const blob = await response.blob();
        if (!task.current()) return;
        const address = URL.createObjectURL(blob);
        const link = node('a', '');
        link.href = address;
        link.download = receipt.filename;
        document.body.appendChild(link);
        try {
          link.click();
        } finally {
          link.remove();
          setTimeout(() => URL.revokeObjectURL(address), 1000);
        }
      } catch (error) {
        if (task.current()) el('export-note').textContent = error.message;
      } finally {
        if (task.current()) {
          task.finish();
          updateExportControls();
        }
      }
    }

    function closePreview(focus = true) {
      abort('export');
      abort('download');
      preview = null;
      exportModal.close();
      updateControls();
      if (focus) el('export').focus();
    }

    closeButton.addEventListener('click', dismiss);
    el('open-submission').addEventListener('click', async () => {
      const pid = manuscript?.project_id || (project && project !== ALL_PROJECTS ? project : '');
      try {
        if (pid && typeof window.ProjectWorkbench?.openSection === 'function') {
          await window.ProjectWorkbench.openSection(pid, 'submission');
          if (!embedded && !isDirty()) dismiss();
          return;
        }
        if (typeof window.ProjectWorkbench?.open === 'function') {
          await window.ProjectWorkbench.open();
          if (!embedded && !isDirty()) dismiss();
          return;
        }
        if (typeof window.Chat?.setActivity === 'function') {
          window.Chat.setActivity('projects');
          if (!embedded && !isDirty()) dismiss();
          return;
        }
        note('投稿与 Rebuttal 工作台暂未就绪。');
      } catch (error) {
        note('打开投稿与 Rebuttal 未完成：' + error.message);
      }
    });
    el('export-close').addEventListener('click', closePreview);
    dialog.addEventListener('compositionstart', () => { composing = true; });
    dialog.addEventListener('compositionend', () => { composing = false; });
    dialog.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (composing || event.isComposing || event.keyCode === 229) return;
      if (embedded && !exportModal.open) return;
      event.preventDefault();
      if (exportModal.open) closePreview();
      else dismiss();
    });
    if (!embedded) dialog.addEventListener('cancel', event => {
      event.preventDefault();
      if (!composing && !exportModal.open) dismiss();
    });
    exportModal.addEventListener('cancel', event => {
      event.preventDefault();
      if (!composing) closePreview();
    });

    for (const [section, label] of SECTIONS) {
      const control = button('', () => navigate(section));
      control.className = 'ps-section';
      control.dataset.section = section;
      const words = node('span', '', 'ps-muted');
      const issues = node('span', '', 'ps-pill ps-issue');
      words.setAttribute('aria-label', '词数');
      control.appendChild(node('span', label, 'ps-grow'));
      control.appendChild(words);
      control.appendChild(issues);
      el('tree').appendChild(control);
      tree.set(section, {button: control, words, issues});
    }
    for (const key of TABS) {
      const control = el('tab-' + key);
      control.addEventListener('click', () => showTab(key));
      control.addEventListener('keydown', event => {
        const at = TABS.indexOf(key);
        const target = {ArrowRight: (at + 1) % TABS.length, ArrowLeft: (at + TABS.length - 1) % TABS.length,
          Home: 0, End: TABS.length - 1}[event.key];
        if (target === undefined) return;
        event.preventDefault();
        showTab(TABS[target], true);
      });
    }

    // 全局课题切换：手稿精修台已打开时跟随，并刷新手稿列表。
    const onProjectChanged = event => {
      if (session !== owner) return;
      const nextId = typeof event?.detail?.projectId === 'string' ? event.detail.projectId.trim() : '';
      if (!nextId || nextId === project) return;
      if (busy || loading) return;
      project = nextId;
      if (!projectNames.has(nextId)) projectNames.set(nextId, event?.detail?.project?.title || nextId);
      rows = [];
      createForm.hidden = true;
      selected = 'abstract';
      renderProjects();
      projectPicker.value = project;
      void load({refreshList: true});
    };
    window.addEventListener?.('ra:project-changed', onProjectChanged);

    projectPicker.addEventListener('change', () => {
      if (busy || loading || !discard()) {
        projectPicker.value = project;
        return;
      }
      project = projectPicker.value;
      if (project && project !== ALL_PROJECTS) {
        window.ProjectContext?.setActive?.(project, {phase: 'writing', silent: true});
      }
      rows = [];
      createForm.hidden = true;
      selected = 'abstract';
      return load({refreshList: true});
    });
    manuscriptPicker.addEventListener('change', () => {
      if (busy || loading || !discard()) {
        manuscriptPicker.value = manuscript?.id || '';
        return;
      }
      selected = 'abstract';
      return load({id: manuscriptPicker.value});
    });
    el('new').addEventListener('click', () => {
      createForm.hidden = false;
      el('new-title').focus();
    });
    el('create-cancel').addEventListener('click', () => {
      createForm.hidden = true;
      el('new').focus();
    });
    createForm.addEventListener('submit', event => {
      event.preventDefault();
      const title = el('new-title').value.trim();
      if (!title || busy || loading || !discard()) return;
      return write(API, 'POST', {
        title, venue: el('new-venue').value.trim(), project_id: project === ALL_PROJECTS ? '' : project,
      }, '手稿已创建。', () => {
        createForm.hidden = true;
        el('new-title').value = el('new-venue').value = '';
        selected = 'abstract';
        renderEditor();
      });
    });
    editor.addEventListener('input', () => changeText(selected, editor.value));
    bibEditor.addEventListener('input', () => changeText('bibtex', bibEditor.value));
    figureButton.addEventListener('click', () => {
      const section = selected;
      const targetDraft = draft;
      const manuscriptId = manuscript?.id;
      const options = {trigger: figureButton, manuscriptId, section};
      if (targetDraft && section !== 'bibtex' && !busy && !loading) {
        options.onInsertLatex = snippet => {
          if (typeof snippet !== 'string' || !snippet.trim()) throw new Error('配图 LaTeX 代码块为空。');
          if (session !== owner || draft !== targetDraft || busy || loading || (!embedded && selected !== section)) {
            throw new Error('当前论文章节已变更。');
          }
          if (embedded) return open({insertLatex: snippet, section});
          insertLatex(snippet, section);
        };
      }
      window.PaperFigureStudio?.open?.(options);
    });
    el('save').addEventListener('click', () => {
      if (el('save').disabled) return;
      return write(url(), 'PUT', {...patch(), expected_revision: manuscript.revision}, '手稿已保存。');
    });
    el('undo').addEventListener('click', () => {
      if (el('undo').disabled) return;
      return write(url('/undo'), 'POST', {expected_revision: manuscript.revision}, '已撤销上次采纳，审计已更新。');
    });
    el('delete').addEventListener('click', () => {
      if (el('delete').disabled || !window.confirm('永久删除当前手稿及其修订记录？')) return;
      return write(url('?expected_revision=' + manuscript.revision), 'DELETE', undefined, '手稿已删除。');
    });
    el('reload').addEventListener('click', () => {
      if (!discard()) return;
      return load({refreshList: true, id: manuscript?.id});
    });
    el('audit-refresh').addEventListener('click', runAudit);
    el('redteam').addEventListener('click', runReview);
    el('use-llm').addEventListener('change', loadDisclosure);
    el('allow-remote-llm').addEventListener('change', updateControls);
    el('allow-remote-relay').addEventListener('change', updateControls);
    el('export').addEventListener('click', previewExport);
    el('export-mode').addEventListener('change', refreshPreview);
    el('export-refresh').addEventListener('click', refreshPreview);
    el('zip').addEventListener('click', downloadZip);

    showTab('audit');
    if (typeof window.LatexAudit?.mount === 'function') mountCitationAudit();
    renderProjects();
    renderEditor();
    if (embedded) {
      window.StudioHost.mount(dialog, {id: STUDIO_ID, title: '论文精修', navId: 'nav-studio-paper',
        onClose: opts => dismiss({...opts, hostClosing: true}), onSuspend, onResume});
    } else dialog.showModal();
    closeButton.focus();
    void load({refreshList: true, id: context.manuscriptId});
    void loadProjects();
  }

  window.PaperStudio = {open, close: () => session?.close(),
    isOpen: () => Boolean(session) && (!session.embedded || window.StudioHost.isMounted(session.dialog)), renderDiffHtml};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '论文精修',
    navId: 'nav-studio-paper',
    popoverId: 'paper-studio',
    popoverLabel: '📝 论文精修与红队工作台',
    popoverGroup: 'core',
    commandId: 'paper-studio',
    commandTitle: '打开论文精修与审稿红队工作台',
    order: 20,
    open,
  });
}());
