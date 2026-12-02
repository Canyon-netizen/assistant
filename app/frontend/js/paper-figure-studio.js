/* 先剖析、再审计和导出论文配图。 */
(function () {
  'use strict';

  const API = '/api/paper-studio/figures';
  const STUDIO_ID = 'figure';
  const DIALOG_ID = 'ra-paper-figure-studio';
  const CHARTS = new Map([
    ['strip_dot', '散点条带图'], ['box_strip', '箱线图 + 原始点'], ['bar_horizontal', '横向柱图'],
    ['line_band', '折线 + 误差带'], ['scatter_reg', '散点 + 线性拟合'], ['heatmap', '热力图'],
  ]);
  const GOALS = new Set([
    'compare_groups', 'trend_over_steps', 'distribution', 'correlation', 'ablation', 'matrix_heatmap',
  ]);
  const EXAMPLES = {
    ablation: {
      goal: 'ablation', text: `Method,Accuracy
Baseline,81.4
Baseline,82.0
Baseline,81.7
Baseline,82.1
Baseline,81.3
No attention,83.9
No attention,84.3
No attention,83.7
No attention,84.1
No attention,84.0
Ours,86.7
Ours,87.1
Ours,86.9
Ours,87.2
Ours,86.6`,
    },
    training: {
      goal: 'trend_over_steps', text: `step\tmethod\tvalidation_loss
0\tBaseline\t1.40
0\tBaseline\t1.38
500\tBaseline\t1.09
500\tBaseline\t1.06
1000\tBaseline\t0.89
1000\tBaseline\t0.87
1500\tBaseline\t0.83
1500\tBaseline\t0.81
0\tOurs\t1.39
0\tOurs\t1.41
500\tOurs\t0.98
500\tOurs\t0.94
1000\tOurs\t0.72
1000\tOurs\t0.70
1500\tOurs\t0.60
1500\tOurs\t0.57`,
    },
  };
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
  let active = null;

  const chartOptions = [...CHARTS].map(([key, name]) =>
    '<option value="' + escapeHtml(key) + '">' + escapeHtml(name) + '</option>').join('');
  const markup = `
    <header class="pfs-header">
      <h2 id="pfs-heading">📊 论文配图顾问与出版出图</h2>
      <button id="pfs-close" type="button" autofocus>关闭</button>
    </header>
    <div class="pfs-layout">
      <section class="pfs-pane" aria-labelledby="pfs-data-heading">
        <h3 id="pfs-data-heading">数据与论证</h3>
        <label>CSV、TSV 或 JSON 对象数组
          <textarea id="pfs-data" spellcheck="false" rows="12" aria-describedby="pfs-data-limit"></textarea>
        </label>
        <p id="pfs-data-limit" class="pfs-muted">最多 256 KiB、2,000 行、24 列。</p>
        <div class="pfs-row">
          <button id="pfs-example-ablation" type="button">消融实验对比示例</button>
          <button id="pfs-example-training" type="button">训练曲线多组示例</button>
        </div>
        <label>论证目标
          <select id="pfs-goal">
            <option value="compare_groups">分组对比</option><option value="trend_over_steps">趋势变化</option>
            <option value="distribution">分布特征</option><option value="correlation">相关性</option>
            <option value="ablation">消融增量</option><option value="matrix_heatmap">热力图</option>
          </select>
        </label>
        <div class="pfs-fields">
          <label>会议或期刊
            <select id="pfs-venue">
              <option value="neurips">NeurIPS</option><option value="icml">ICML</option>
              <option value="cvpr">CVPR</option><option value="ieee">IEEE</option>
              <option value="nature">Nature</option><option value="chinese_core">中文核心</option>
            </select>
          </label>
          <label>栏宽
            <select id="pfs-column"><option value="single">单栏</option><option value="double">双栏</option></select>
          </label>
        </div>
        <details>
          <summary>审核指定图型或配色</summary>
          <div class="pfs-fields">
            <label>指定图型
              <select id="pfs-requested">
                <option value="">自动推荐</option>${chartOptions}
                <option value="pie">饼图</option><option value="3d_pie">三维饼图</option>
              </select>
            </label>
            <label>配色
              <select id="pfs-palette">
                <option value="">自动</option><option value="okabe-ito">Okabe-Ito</option>
                <option value="viridis">Viridis</option><option value="rdbu_r">RdBu_r（零中心）</option>
                <option value="jet">Jet</option><option value="rainbow">Rainbow</option>
              </select>
            </label>
          </div>
          <label class="pfs-check"><input id="pfs-truncate" type="checkbox"> 柱状图使用非零基线</label>
          <label class="pfs-check"><input id="pfs-dual" type="checkbox"> 使用双 Y 轴</label>
        </details>
        <button id="pfs-advise" type="button" class="pfs-primary">🔍 先剖析数据并推荐图型</button>
      </section>
      <div class="pfs-pane pfs-results">
        <p id="pfs-status" role="status" aria-live="polite"></p>
        <section id="pfs-analysis" aria-labelledby="pfs-analysis-heading" hidden>
          <h3 id="pfs-analysis-heading">顾问诊断</h3>
          <div id="pfs-profile" class="pfs-card"></div>
          <div id="pfs-pitfalls" aria-live="polite"></div>
          <div id="pfs-charts" class="pfs-row" role="group" aria-label="选择图型"></div>
          <p id="pfs-reason" class="pfs-muted"></p>
        </section>
        <section id="pfs-config" aria-labelledby="pfs-config-heading" hidden>
          <h3 id="pfs-config-heading">出图设置</h3>
          <label>图表标题 <input id="pfs-title" type="text" maxlength="300"></label>
          <div class="pfs-fields">
            <label>X 列 <select id="pfs-x"></select></label>
            <label>Y 列 <select id="pfs-y"></select></label>
            <label>分组列 <select id="pfs-group"></select></label>
            <label id="pfs-error-label" hidden>误差列 <select id="pfs-error"></select></label>
            <label id="pfs-mode-label">误差口径
              <select id="pfs-error-mode">
                <option value="sd">样本标准差 SD</option><option value="sem">均值标准误 SEM</option>
                <option value="ci95">95% t 置信区间</option><option value="provided">使用误差列</option>
                <option value="none">不显示误差</option>
              </select>
            </label>
          </div>
          <p id="pfs-heatmap-help" class="pfs-muted" hidden>长表用 X 和分组列确定单元格，用 Y 取值。宽表使用全部数值指标列。</p>
          <label class="pfs-check"><input id="pfs-gray" type="checkbox"> 灰度预览</label>
          <button id="pfs-render" type="button" class="pfs-primary">✨ 生成出版级矢量图</button>
        </section>
        <section id="pfs-output" aria-labelledby="pfs-output-heading" hidden>
          <h3 id="pfs-output-heading">矢量预览</h3>
          <div id="pfs-canvas" class="pfs-preview"></div>
          <p id="pfs-takeaway"></p>
          <div class="pfs-row pfs-export">
            <a id="pfs-pdf" download>下载矢量 PDF</a>
            <a id="pfs-svg" download>下载矢量 SVG</a>
            <a id="pfs-py" download>下载 Matplotlib 脚本</a>
            <button id="pfs-copy" type="button">复制 LaTeX 代码块</button>
          </div>
          <p id="pfs-latex-help" class="pfs-muted" hidden>此图注含 Unicode 字符，请用 XeLaTeX + ctex 编译。使用 pdfLaTeX 时可将图注改成 ASCII。</p>
          <label>LaTeX 代码块
            <textarea id="pfs-latex" rows="5" readonly spellcheck="false" aria-describedby="pfs-latex-help"></textarea>
          </label>
          <button id="pfs-insert" type="button" class="pfs-primary" hidden>📥 一键插入当前论文章节</button>
        </section>
      </div>
    </div>`;

  function ensureStyles() {
    if (document.getElementById('ra-pfs-styles')) return;
    const style = document.createElement('style');
    style.id = 'ra-pfs-styles';
    style.textContent = `
      #${DIALOG_ID} {
        color:var(--fg); background:var(--bg-elevated); border:1px solid var(--border-strong); border-radius:var(--radius-lg, 12px);
        padding:0; width:min(1120px,94vw); max-width:none; max-height:92vh; margin:auto;
        font:var(--fs-md, 14px)/1.5 var(--font-ui, system-ui, sans-serif);
        box-shadow:0 20px 60px color-mix(in srgb, var(--fg-strong) 18%, rgba(0, 0, 0, 0.42));
      }
      #${DIALOG_ID}::backdrop {background:rgba(0, 0, 0, 0.54)}
      #${DIALOG_ID} * {box-sizing:border-box}
      #${DIALOG_ID} [hidden] {display:none !important}
      #${DIALOG_ID} :is(h2,h3,p) {margin:0; overflow-wrap:anywhere}
      #${DIALOG_ID} h2 {font-size:var(--fs-lg, 16px); color:var(--fg-strong)}
      #${DIALOG_ID} h3 {font-size:var(--fs-md, 14px); color:var(--fg-strong)}
      #${DIALOG_ID} .pfs-header {
        display:flex; gap:10px; align-items:center; justify-content:space-between;
        position:sticky; top:0; z-index:1; background:var(--bg-elevated); padding:12px 18px; border-bottom:1px solid var(--border);
      }
      #${DIALOG_ID} .pfs-layout {display:grid; grid-template-columns:minmax(240px,1fr) minmax(0,1.8fr)}
      #${DIALOG_ID} .pfs-pane {display:grid; gap:10px; padding:16px 18px; align-content:start; min-width:0}
      #${DIALOG_ID} .pfs-pane:first-child {background:var(--bg-sidebar); border-right:1px solid var(--border)}
      #${DIALOG_ID} section {display:grid; gap:9px}
      #${DIALOG_ID} .pfs-fields {display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px}
      #${DIALOG_ID} .pfs-row {display:flex; flex-wrap:wrap; align-items:center; gap:6px}
      #${DIALOG_ID} label {display:grid; gap:3px; font-weight:550; min-width:0; color:var(--fg)}
      #${DIALOG_ID} label.pfs-check {display:flex; align-items:center; gap:5px}
      #${DIALOG_ID} :is(button,select,textarea,input:not([type="checkbox"]),.pfs-export a) {
        font:inherit; color:var(--fg); background:var(--bg-input); min-width:0; border:1px solid var(--border);
        border-radius:var(--radius, 6px); padding:6px 9px; margin:0;
      }
      #${DIALOG_ID} :is(textarea,select,input:not([type="checkbox"])) {width:100%}
      #${DIALOG_ID} textarea {font:var(--fs-sm, 12px)/1.5 var(--font-mono, ui-monospace, monospace); resize:vertical}
      #${DIALOG_ID} :is(button,.pfs-export a,summary) {cursor:pointer}
      #${DIALOG_ID} :is(button,.pfs-export a):hover {background:var(--bg-hover); border-color:var(--border-strong)}
      #${DIALOG_ID} :focus-visible {outline:2px solid var(--focus-ring, var(--accent)); outline-offset:2px}
      #${DIALOG_ID} .pfs-primary {background:var(--accent); border-color:var(--accent); color:var(--on-accent); font-weight:650}
      #${DIALOG_ID} .pfs-primary:hover {background:var(--accent-hover); border-color:var(--accent-hover)}
      #${DIALOG_ID} button:disabled {opacity:.55; cursor:default}
      #${DIALOG_ID} button[aria-pressed="true"] {
        background:var(--accent-soft); border-color:var(--accent-ink); color:var(--fg-strong);
      }
      #${DIALOG_ID} .pfs-muted {color:var(--fg-dim); font-size:var(--fs-sm, 12px)}
      #${DIALOG_ID} .pfs-card {padding:8px 11px; border:1px solid var(--border); border-radius:var(--radius-md, 8px); background:var(--bg-elevated)}
      #${DIALOG_ID} .pfs-finding {border-left:4px solid currentColor; padding:6px 9px; margin-top:5px; border-radius:var(--radius-sm, 4px)}
      #${DIALOG_ID} .pfs-block {color:var(--error); background:color-mix(in srgb, var(--error) 12%, var(--bg-elevated))}
      #${DIALOG_ID} .pfs-warn {color:var(--warning); background:color-mix(in srgb, var(--warning) 12%, var(--bg-elevated))}
      #${DIALOG_ID} .pfs-preview {padding:8px; border:1px solid var(--border); border-radius:var(--radius, 6px); overflow:auto; background:var(--bg-elevated)}
      #${DIALOG_ID} .pfs-preview img {display:block; width:100%; max-height:470px; object-fit:contain}
      #${DIALOG_ID} .pfs-export a {text-decoration:none}
      #${DIALOG_ID} #pfs-status:empty {display:none}
      @media (max-width:680px) {
        #${DIALOG_ID} .pfs-layout {grid-template-columns:minmax(0,1fr)}
        #${DIALOG_ID} .pfs-pane:first-child {border-right:0; border-bottom:1px solid var(--border)}
      }
      #${DIALOG_ID}.ra-studio-embedded {color:var(--fg); background:var(--bg);}
      #${DIALOG_ID}.ra-studio-embedded .pfs-layout {flex:1; min-height:0; overflow:auto;}
      #${DIALOG_ID}.ra-studio-embedded :is(.pfs-header, .pfs-pane:first-child, .pfs-card) {
        background:var(--bg-elevated); border-color:var(--border);
      }
      #${DIALOG_ID}.ra-studio-embedded :is(button,select,textarea,input:not([type="checkbox"]),.pfs-export a) {
        color:var(--fg); background:var(--bg-input); border-color:var(--border);
      }
      #${DIALOG_ID}.ra-studio-embedded :is(button,.pfs-export a):hover {background:var(--bg-hover);}
      #${DIALOG_ID}.ra-studio-embedded .pfs-primary {
        color:var(--on-accent); background:var(--accent); border-color:var(--accent);
      }
      #${DIALOG_ID}.ra-studio-embedded .pfs-primary:hover {background:var(--accent-hover);}
      #${DIALOG_ID}.ra-studio-embedded button[aria-pressed="true"] {
        background:var(--bg-active); border-color:var(--border-strong); color:var(--fg-strong);
      }
      #${DIALOG_ID}.ra-studio-embedded .pfs-muted {color:var(--fg-dim);}
      @container studio-canvas (max-width:680px) {
        #${DIALOG_ID} .pfs-layout {grid-template-columns:minmax(0,1fr)}
        #${DIALOG_ID} .pfs-pane:first-child {border-right:0; border-bottom:1px solid var(--border)}
      }
    `;
    document.head.appendChild(style);
  }

  function status(s, message, error = false) {
    s.el('status').textContent = message;
    s.el('status').className = error ? 'pfs-finding pfs-block' : '';
  }

  function cancel(s) {
    s.request?.controller.abort();
    s.request = null;
    s.el('advise').disabled = false;
    s.el('render').disabled = false;
  }

  function clearPreview(s) {
    s.el('output').hidden = true;
    s.el('preview').removeAttribute('src');
    for (const ext of ['pdf', 'svg', 'py']) s.el(ext).removeAttribute('href');
    s.el('latex').value = '';
    s.el('latex-help').hidden = true;
    if (s.previewUrl) URL.revokeObjectURL(s.previewUrl);
    s.previewUrl = null;
    s.result = null;
  }

  function invalidateAdvice(s) {
    cancel(s);
    clearPreview(s);
    s.advice = null;
    s.chart = null;
    s.el('analysis').hidden = true;
    s.el('config').hidden = true;
    status(s, '');
  }

  function invalidateRender(s) {
    cancel(s);
    clearPreview(s);
    status(s, '');
  }

  function requestConfig(s) {
    return {
      raw_text: s.el('data').value, goal: s.el('goal').value,
      venue: s.el('venue').value, column: s.el('column').value,
      palette: s.el('palette').value || null, y_truncated: s.el('truncate').checked,
      dual_y: s.el('dual').checked,
    };
  }

  async function post(s, kind, body, accept) {
    cancel(s);
    const request = {controller: new AbortController(), kind};
    s.request = request;
    s.el(kind).disabled = true;
    status(s, kind === 'advise' ? '正在剖析数据…' : '正在生成矢量图…');
    const current = () => active === s && s.request === request && !request.controller.signal.aborted;
    try {
      const response = await fetch(API + '/' + kind, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, cache: 'no-store',
        credentials: 'same-origin', signal: request.controller.signal, body: JSON.stringify(body),
      });
      if (!current()) return;
      const data = await response.json();
      if (!current()) return;
      if (!response.ok) {
        if (Array.isArray(data.pitfalls)) showPitfalls(s, data.pitfalls);
        throw new Error(typeof data.detail === 'string' ? data.detail : data.error || '配图请求失败。');
      }
      accept(s, data);
    } catch (error) {
      if (current()) status(s, error.message || '配图请求失败，请重试。', true);
    } finally {
      if (s.request === request) {
        s.request = null;
        s.el(kind).disabled = false;
      }
    }
  }

  function showPitfalls(s, findings) {
    s.el('pitfalls').innerHTML = (findings || []).map(finding => {
      const blocked = finding.severity === 'block';
      return '<div class="pfs-finding pfs-' + (blocked ? 'block' : 'warn') + '"><strong>'
        + (blocked ? '阻断' : '警告') + ' · ' + escapeHtml(finding.message) + '</strong><p>'
        + escapeHtml(finding.fix) + '</p></div>';
    }).join('');
  }

  function setColumns(select, entries, value, empty) {
    select.textContent = '';
    for (const [id, description] of [['', empty], ...entries]) {
      const option = document.createElement('option');
      option.value = id;
      option.textContent = description;
      select.appendChild(option);
    }
    select.value = value ?? '';
  }

  function syncError(s) {
    const interval = !['box_strip', 'scatter_reg', 'heatmap'].includes(s.chart);
    s.el('mode-label').hidden = !interval;
    s.el('error-label').hidden = !interval || s.el('error-mode').value !== 'provided';
    s.el('heatmap-help').hidden = s.chart !== 'heatmap';
  }

  function chooseChart(s, chart, reason) {
    s.chart = chart;
    s.el('reason').textContent = reason || '';
    for (const button of s.el('charts').children) {
      button.setAttribute('aria-pressed', String(button.dataset.chart === chart));
    }
    syncError(s);
  }

  function showAdvice(s, result) {
    const {profile, recommended_columns: selected} = result;
    const entries = Object.entries(profile.columns);
    clearPreview(s);
    s.advice = result;
    const skewed = entries.filter(([, info]) => Math.abs(info.skewness ?? 0) >= 1).map(([name]) => name);
    const summary = [profile.row_count + ' 行', profile.column_count + ' 列',
      '有效分组最小 n = ' + result.min_group_n, result.width_in + ' in'];
    if (result.venue?.typography) summary.push(result.venue.typography);
    if (skewed.length) summary.push('偏度较高 · ' + skewed.join('、'));
    s.el('profile').textContent = summary.join(' · ');
    showPitfalls(s, result.pitfalls);
    const all = entries.map(([name]) => [name, name]);
    const numeric = entries.filter(([, info]) => info.value_kind === 'number').map(([name]) => [name, name]);
    setColumns(s.el('x'), all, selected.x_col, '观察序号 / 无');
    setColumns(s.el('y'), numeric, selected.y_col, '选择数值列');
    setColumns(s.el('group'), all, selected.group_col, '无分组');
    setColumns(s.el('error'), numeric, selected.error_col, '选择误差列');

    const requested = s.el('requested').value;
    const candidate = [{chart: result.recommended_chart, reason: result.recommendation_reason},
      ...(result.alternatives || [])];
    const blocked = (result.pitfalls || []).some(finding => finding.severity === 'block');
    if (CHARTS.has(requested) && !candidate.some(item => item.chart === requested) && !blocked) {
      candidate.push({chart: requested, reason: '按指定图型绘制。'});
    }
    const list = s.el('charts');
    list.textContent = '';
    for (const [index, item] of candidate.entries()) {
      if (!CHARTS.has(item.chart)) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.chart = item.chart;
      button.textContent = (index === 0 ? '首选 · ' : '备选 · ') + CHARTS.get(item.chart);
      button.addEventListener('click', () => {
        invalidateRender(s);
        chooseChart(s, item.chart, item.reason);
      });
      list.appendChild(button);
    }
    const choice = (!blocked && candidate.find(item => item.chart === requested)) || candidate[0];
    chooseChart(s, choice.chart, choice.reason);
    s.el('analysis').hidden = false;
    s.el('config').hidden = false;
    status(s, '数据剖析完成，可选择图型并调整出图设置。');
  }

  function showFigure(s, result) {
    if (typeof result.svg !== 'string' || typeof result.latex_snippet !== 'string' || typeof result.figure_id !== 'string'
        || !/^[A-Za-z0-9_-]{1,64}$/.test(result.figure_id)) {
      throw new Error('出图响应格式无效。');
    }
    const links = result.download_urls || {};
    for (const ext of ['pdf', 'svg', 'py']) {
      if (links[ext] !== API + '/' + result.figure_id + '.' + ext) throw new Error('下载链接格式无效。');
    }
    clearPreview(s);
    // SVG 只在 img 的静态图像模式中加载。此处禁止插入任何响应 HTML 或 SVG 节点。
    s.previewUrl = URL.createObjectURL(new Blob([result.svg], {type: 'image/svg+xml'}));
    s.el('preview').src = s.previewUrl;
    s.el('preview').alt = s.el('title').value || CHARTS.get(s.chart) || '出版级论文图预览';
    for (const ext of ['pdf', 'svg', 'py']) s.el(ext).href = links[ext];
    s.el('latex').value = result.latex_snippet;
    s.el('latex-help').hidden = result.computed_stats?.requires_xelatex !== true;
    s.el('takeaway').textContent = result.computed_stats?.takeaway || '';
    showPitfalls(s, result.pitfalls);
    s.result = result;
    s.el('output').hidden = false;
    status(s, '矢量图已生成。');
  }

  function render(s) {
    if (!s.advice || !CHARTS.has(s.chart)) return;
    const selected = id => s.el(id).value || null;
    return post(s, 'render', {
      ...requestConfig(s), chart: s.chart, title: s.el('title').value,
      x_col: selected('x'), y_col: selected('y'), group_col: selected('group'), error_col: selected('error'),
      error_mode: s.el('error-mode').value, grayscale_preview: s.el('gray').checked,
    }, showFigure);
  }

  async function copyLatex(s) {
    const result = s.result;
    if (!result) return;
    try {
      await navigator.clipboard.writeText(result.latex_snippet);
      if (active === s && s.result === result) status(s, '已复制 LaTeX 代码块。');
    } catch {
      if (active !== s || s.result !== result) return;
      s.el('latex').focus();
      s.el('latex').select();
      if (document.execCommand?.('copy')) status(s, '已复制 LaTeX 代码块。');
      else status(s, 'LaTeX 已选中，可用系统快捷键复制。');
    }
  }

  async function insertLatex(s) {
    const insert = s.context.onInsertLatex ?? s.context.onInsert;
    if (!s.result || s.inserting || typeof insert !== 'function') return;
    s.inserting = true;
    s.el('insert').disabled = true;
    try {
      await insert(s.result.latex_snippet, {
        manuscriptId: s.context.manuscriptId, section: s.context.section, figureId: s.result.figure_id,
      });
      if (active === s) status(s, 'LaTeX 代码块已插入当前论文章节。');
    } catch {
      if (active === s) status(s, '无法插入章节，可复制 LaTeX 代码块。', true);
    } finally {
      s.inserting = false;
      s.el('insert').disabled = false;
    }
  }

  function close(opts = {}) {
    const s = active;
    if (!s) return;
    active = null;
    cancel(s);
    clearPreview(s);
    if (s.embedded) window.StudioHost.unmount(s.dialog, {restoreView: !opts?.switching});
    else {
      if (s.dialog.open) s.dialog.close();
      s.dialog.remove();
      if (!opts?.switching && s.trigger?.isConnected) s.trigger.focus();
    }
  }

  function open(context = {}) {
    if (window.StudioHost?.resume?.(STUDIO_ID, context)) return;
    const embedded = window.StudioHost?.canEmbed?.() === true;
    const trigger = context.trigger || active?.trigger || document.activeElement;
    if (active) {
      const updatesContext = ['initialCsv', 'dataText', 'goal', 'onInsertLatex', 'manuscriptId', 'section'].some(key => Object.hasOwn(context, key));
      if (embedded && !updatesContext) return;
      close({switching: embedded});
    }
    ensureStyles();
    const dialog = document.createElement(embedded ? 'section' : 'dialog');
    dialog.id = DIALOG_ID;
    if (!embedded) dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'pfs-heading');
    dialog.innerHTML = markup;
    if (!embedded) document.body.appendChild(dialog);
    const s = {context, trigger, dialog, embedded, el: id => dialog.querySelector('#pfs-' + id)};
    const preview = document.createElement('img');
    preview.id = 'pfs-preview';
    preview.alt = '出版级论文图预览';
    s.el('canvas').appendChild(preview);
    active = s;
    const on = (id, name, listener) => s.el(id).addEventListener(name, listener);
    const initialData = typeof context.dataText === 'string' ? context.dataText
      : typeof context.initialCsv === 'string' ? context.initialCsv : '';
    s.el('data').value = initialData;
    if (typeof context.goal === 'string' && GOALS.has(context.goal)) {
      s.el('goal').value = context.goal;
    }
    s.el('insert').hidden = typeof (context.onInsertLatex ?? context.onInsert) !== 'function';
    on('close', 'click', close);
    for (const [example, config] of Object.entries(EXAMPLES)) {
      on('example-' + example, 'click', () => {
        s.el('data').value = config.text;
        s.el('goal').value = config.goal;
        s.el('requested').value = '';
        invalidateAdvice(s);
      });
    }
    on('data', 'input', () => invalidateAdvice(s));
    for (const id of ['goal', 'venue', 'column', 'requested', 'palette', 'truncate', 'dual']) {
      on(id, 'change', () => invalidateAdvice(s));
    }
    for (const id of ['x', 'y', 'group', 'error', 'error-mode']) {
      on(id, 'change', () => {
        invalidateRender(s);
        syncError(s);
      });
    }
    on('title', 'input', () => invalidateRender(s));
    on('gray', 'change', () => {
      if (s.result || s.request?.kind === 'render') return render(s);
    });
    on('advise', 'click', () => {
      const body = requestConfig(s);
      if (!body.raw_text.trim()) {
        status(s, '请先粘贴数据或载入示例。', true);
        s.el('data').focus();
        return;
      }
      return post(s, 'advise', {...body, requested_chart: s.el('requested').value || null}, showAdvice);
    });
    on('render', 'click', () => render(s));
    on('copy', 'click', () => copyLatex(s));
    on('insert', 'click', () => insertLatex(s));
    dialog.addEventListener('compositionstart', () => { s.composing = true; });
    dialog.addEventListener('compositionend', () => { s.composing = false; });
    dialog.addEventListener('keydown', event => {
      if (embedded || event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      if (!event.isComposing && !s.composing && event.keyCode !== 229) close();
    });
    if (embedded) {
      window.StudioHost.mount(dialog, {
        id: STUDIO_ID, title: '论文配图', navId: 'nav-studio-figure', onClose: close,
        onSuspend() {
          const pending = s.request;
          cancel(s);
          s.composing = false;
          if (pending) status(s, '配图请求已暂停，可重新运行。');
        },
        onResume(options) {
          if (!options) return;
          if (['onInsertLatex', 'onInsert', 'manuscriptId', 'section'].some(key => Object.hasOwn(options, key))) {
            s.context = {...s.context, ...options};
            s.el('insert').hidden = typeof (options.onInsertLatex ?? options.onInsert) !== 'function';
          }
          const incomingData = typeof options.dataText === 'string' ? options.dataText
            : typeof options.initialCsv === 'string' ? options.initialCsv : null;
          const incomingGoal = typeof options.goal === 'string' && GOALS.has(options.goal) ? options.goal : null;
          if (incomingData !== null || incomingGoal !== null) {
            if (incomingData !== null) s.el('data').value = incomingData;
            if (incomingGoal !== null) s.el('goal').value = incomingGoal;
            invalidateAdvice(s);
          }
        },
      });
    } else {
      dialog.addEventListener('cancel', event => {
        event.preventDefault();
        if (!s.composing) close();
      });
      dialog.addEventListener('close', () => {
        if (active === s && !dialog.open) close();
      });
      dialog.showModal();
    }
    s.el('close').focus();
  }

  window.PaperFigureStudio = {open, close,
    isOpen: () => !!active && (active.embedded ? window.StudioHost.isMounted(active.dialog) : Boolean(active.dialog.open))};
  window.RAShellRegistry?.registerStudio?.({
    id: STUDIO_ID,
    title: '论文配图',
    navId: 'nav-studio-figure',
    popoverId: 'paper-figure',
    popoverLabel: '📊 论文配图顾问',
    popoverGroup: 'core',
    commandId: 'paper-figure',
    commandTitle: '打开论文配图顾问与出版级出图',
    order: 30,
    open,
  });
}());
