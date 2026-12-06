/* DeepSeek Harness 风格空态科研与专业办公场景启动器 */
(() => {
  'use strict';

  const STORAGE_KEY = 'ra_dsh_scenario_cat_v1';
  const CATEGORIES = [
    { id: 'featured', label: '精选场景' },
    { id: 'research', label: '科研工作流' },
    { id: 'office', label: '专业办公' },
  ];

  const SCENARIOS = [
    {
      id: 'lit_review',
      category: 'research',
      featured: true,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H11a2 2 0 0 1 2 2v14a1.5 1.5 0 0 0-1.5-1.5H6.5A2.5 2.5 0 0 1 4 15z"/><path d="M20 5.5A2.5 2.5 0 0 0 17.5 3H13a2 2 0 0 0-2 2v14a1.5 1.5 0 0 1 1.5-1.5h5A2.5 2.5 0 0 0 20 15z"/></svg>',
      title: '深度文献综述与对比矩阵',
      subtitle: '结合本地论文库与学术联网，输出带 [n] 引用的方法对比表与研究空白。',
      prompt: '请结合本地文献库与学术联网检索，围绕以下研究主题做深度文献综述：先梳理演进脉络，再按「核心机制 / 数据集 / 指标 / 局限」输出 Markdown 对比矩阵（就近标注 [n] 引用），最后提炼 3 个尚未解决的研究空白：',
    },
    {
      id: 'redteam_rebuttal',
      category: 'research',
      featured: true,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 4 7v5c0 5 3.4 8.5 8 9 4.6-.5 8-4 8-9V7Z"/><path d="M9.5 12.5 11 14l3.5-4"/></svg>',
      title: '论文红队审稿与 Rebuttal',
      subtitle: '以顶会 Reviewer #2 视角逐条挑刺、排序补实验优先级并起草回应。',
      prompt: '请以顶会 Reviewer #2 视角对以下论文或实验思路做红队审稿：1) 列出最致命的 3–5 个新颖性/方法/实验公平性漏洞；2) 给出最低成本的补实验优先级；3) 若已有审稿意见，请直接生成逐条强证回应（Rebuttal）矩阵：',
    },
    {
      id: 'academic_slides',
      category: 'research',
      featured: false,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4M7.5 12l3-3 2.5 2.5 3.5-4"/></svg>',
      title: '组会汇报与答辩 PPT',
      subtitle: '按学术叙事逻辑拆分页结构、核心论据、配图建议与演讲稿。',
      prompt: '请帮我策划一份学术组会 / 答辩汇报 PPT：按「研究动机 → 核心矛盾 → 方法直觉 → 主实验与消融 → 局限与下一步」拆出逐页大纲，每页包含标题、核心论据要点、建议图表形式与 30 秒口述讲稿：',
    },
    {
      id: 'latex_experiment',
      category: 'research',
      featured: false,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h10M4 12h16M4 17h12"/><path d="m16 4 4 4-4 4"/></svg>',
      title: 'LaTeX 润色与实验设计',
      subtitle: '英文学术表达润色、符号统一、Kill Test 与消融实验蓝图。',
      prompt: '请对以下内容进行顶会风格学术润色或实验方案设计：1) 若为英文草稿，保持原意做精准、克制的学术润色并统一数学符号；2) 若为研究想法，输出包含基线、划分、统计检验与 Kill Test 判据的实验设计表：',
    },
    {
      id: 'tech_report_docx',
      category: 'office',
      featured: true,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5M9 13h6M9 17h4"/></svg>',
      title: '专业报告与方案文档',
      subtitle: '起草结构清晰的立项书、技术方案或调研报告，支持一键导出 Word/MD。',
      prompt: '请帮我起草一份结构严谨的专业方案 / 调研报告：包含「执行摘要、背景与目标、总体架构/实施路径、风险与应对、里程碑排期」，使用清晰的小标题与对比表格，便于直接导出为 Markdown / Word 交付：',
    },
    {
      id: 'weekly_meeting_brief',
      category: 'office',
      featured: true,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 9h8M8 13h6M8 17h4"/></svg>',
      title: '周报总结与会议纪要',
      subtitle: '自动提炼本周核心进展、关键决策、风险阻塞与下一步行动项。',
      prompt: '请将以下零散记录整理为高信噪比的周报或会议纪要：按「本周核心产出（含可量化结果） / 关键结论与决策 / 阻塞风险与需协调项 / 下周行动清单（负责人 + 截止时间）」结构化输出：',
    },
    {
      id: 'data_chart_script',
      category: 'office',
      featured: false,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20V6M4 20h16"/><rect x="7" y="12" width="3" height="8" rx="0.5"/><rect x="12" y="8" width="3" height="12" rx="0.5"/><rect x="17" y="10" width="3" height="10" rx="0.5"/></svg>',
      title: '科研图表与数据分析',
      subtitle: '编写出版级 Matplotlib / Seaborn / TikZ 绘图代码与统计检验脚本。',
      prompt: '请先分析我的数据特征与论证目标，推荐最合适的图型并规避常见可视化误区，再给出可运行的出版级 Matplotlib / Seaborn（色盲安全配色、矢量导出）或统计学检验脚本：',
    },
    {
      id: 'doc_deep_compare',
      category: 'office',
      featured: false,
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="8" height="16" rx="1.5"/><rect x="13" y="4" width="8" height="16" rx="1.5"/><path d="M6 9h2M6 13h2M16 9h2M16 13h2"/></svg>',
      title: '长文档精读与差异拆解',
      subtitle: '拖入 PDF / 文档 / 代码文件，快速提炼结构化摘要与多版本对比。',
      prompt: '请结合我附带或引用的文档内容，做结构化精读与关键差异拆解：1) 一句话核心结论；2) 关键条款/指标/机制对照表；3) 需要人工复核的风险点与待确认问题：',
    },
  ];

  let activeCategory = 'featured';
  let lastAppliedPrompt = '';
  let observer = null;
  let initialized = false;

  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (CATEGORIES.some(c => c.id === saved)) activeCategory = saved;
  } catch {}

  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  function getScenarios(category = activeCategory) {
    if (category === 'all') return SCENARIOS.slice();
    if (category === 'featured') return SCENARIOS.filter(s => s.featured);
    return SCENARIOS.filter(s => s.category === category);
  }

  function applyScenario(id) {
    const scenario = SCENARIOS.find(s => s.id === id);
    if (!scenario) return false;
    const input = document.getElementById('input');
    if (!input) {
      window.useSuggestion?.(scenario.prompt);
      lastAppliedPrompt = scenario.prompt;
      return true;
    }
    const current = String(input.value || '').trim();
    const shouldReplace = !current || current === lastAppliedPrompt.trim();
    const nextValue = shouldReplace ? scenario.prompt : `${scenario.prompt}\n\n${current}`;
    if (shouldReplace && typeof window.useSuggestion === 'function') {
      window.useSuggestion(nextValue);
    } else {
      if (window.Chat && window.Chat.currentView !== 'chat' && typeof window.setActivity === 'function') {
        window.setActivity('chat');
      }
      input.value = nextValue;
      input.dispatchEvent?.(new Event('input', { bubbles: true }));
      input.focus?.();
    }
    lastAppliedPrompt = nextValue;
    return true;
  }

  function renderInto(host) {
    if (!host) return;
    const items = getScenarios(activeCategory);
    host.innerHTML = `
      <div class="dsh-scenarios-head">
        <div class="dsh-seg" role="tablist" aria-label="场景分类">
          ${CATEGORIES.map(c => `
            <button type="button" role="tab" class="dsh-seg-btn" data-dsh-cat="${c.id}" aria-selected="${activeCategory === c.id ? 'true' : 'false'}">${escapeHtml(c.label)}</button>
          `).join('')}
        </div>
      </div>
      <div class="dsh-scenario-grid" role="tabpanel">
        ${items.map(s => `
          <button type="button" class="dsh-scenario-card" data-scenario-id="${escapeHtml(s.id)}">
            <span class="dsh-scenario-icon">${s.icon}</span>
            <span class="dsh-scenario-copy">
              <strong>${escapeHtml(s.title)}</strong>
              <span>${escapeHtml(s.subtitle)}</span>
            </span>
          </button>
        `).join('')}
      </div>
    `;
  }

  function setCategory(category) {
    if (!CATEGORIES.some(c => c.id === category)) return false;
    activeCategory = category;
    try { localStorage.setItem(STORAGE_KEY, category); } catch {}
    const host = document.getElementById('dsh-scenarios');
    if (host) renderInto(host);
    return true;
  }

  function mount() {
    const messages = document.getElementById('messages');
    const empty = messages?.querySelector?.('#empty-state');
    if (!empty || typeof document.createElement !== 'function') return null;
    if (empty.closest?.('#copilot-chat-slot')) return null;
    let host = empty.querySelector?.('#dsh-scenarios') || document.getElementById('dsh-scenarios');
    if (!host || !empty.contains?.(host)) {
      host = document.createElement('section');
      host.id = 'dsh-scenarios';
      host.className = 'dsh-scenarios';
      host.setAttribute('aria-label', '科研与专业办公场景');
      host.addEventListener('click', event => {
        const tab = event.target?.closest?.('[data-dsh-cat]');
        if (tab) {
          setCategory(tab.dataset.dshCat);
          return;
        }
        const card = event.target?.closest?.('[data-scenario-id]');
        if (card) applyScenario(card.dataset.scenarioId);
      });
      empty.appendChild(host);
    }
    renderInto(host);
    return host;
  }

  function init() {
    if (initialized) return;
    initialized = true;
    mount();
    const messages = document.getElementById('messages');
    if (messages && typeof MutationObserver === 'function' && !observer) {
      observer = new MutationObserver(() => {
        if (messages.querySelector?.('#empty-state') && !messages.querySelector?.('#dsh-scenarios')) {
          mount();
        }
      });
      observer.observe(messages, { childList: true });
    }
    window.addEventListener?.('ra:session-changed', () => setTimeout(mount, 0));
    window.addEventListener?.('activity-changed', () => setTimeout(mount, 0));
    document.addEventListener?.('ra:assembled', mount);
  }

  window.DshScenarios = Object.freeze({
    init,
    mount,
    setCategory,
    getScenarios,
    applyScenario,
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
