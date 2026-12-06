/* 对话脑图从已保存的问答生成。任务关联只记录所选的会话。 */
(function () {
  'use strict';

  const sessionsApi = '/api/chat/sessions';
  const tasksApi = '/api/proactive/task-reminders/';
  const pageSize = 100;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
  const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter('zh', {granularity: 'word'}) : null;
  const stopWords = new Set([
    '这个', '那个', '一下', '如何', '什么', '哪些', '怎么', '我们', '需要', '可以', '帮我', '帮忙',
    '一下子', '一个', '问题', '继续', '请问', 'the', 'and', 'what', 'how', 'can', 'with', 'please', 'about', 'would',
  ]);
  let current;

  function turnsFrom(messages) {
    const turns = [];
    let turn;
    for (const [index, message] of messages.entries()) {
      if (!message || typeof message.content !== 'string' || !message.content.trim()) continue;
      if (message.role === 'user') {
        turn = {index, question: message.content, answers: [], number: turns.length + 1};
        turns.push(turn);
      } else if (message.role === 'assistant') {
        if (!turn) {
          turn = {index, question: '', answers: [], number: turns.length + 1};
          turns.push(turn);
        }
        turn.answers.push(message.content);
      }
    }
    return turns;
  }

  function termsFor(turn) {
    const sample = (turn.question || turn.answers[0] || '').normalize('NFKC').toLowerCase().slice(0, 800);
    const words = segmenter
      ? Array.from(segmenter.segment(sample)).filter(item => item.isWordLike).map(item => item.segment)
      : (sample.match(/[\p{L}\p{N}]+/gu) || []).flatMap(word => {
          if (!/^\p{Script=Han}{3,}$/u.test(word)) return [word];
          const characters = Array.from(word);
          return characters.slice(1).map((character, index) => characters[index] + character);
        });
    return new Set(words.filter(word => word.length >= 2 && /\p{L}/u.test(word) && !stopWords.has(word)));
  }

  function topicalGroups(turns) {
    const groups = [];
    const byTerm = new Map();
    for (const turn of turns) {
      const terms = termsFor(turn);
      const overlap = new Map();
      for (const term of terms) {
        for (const group of byTerm.get(term) || []) {
          if (!overlap.has(group)) overlap.set(group, []);
          overlap.get(group).push(term);
        }
      }
      let match = null;
      let matchedTerms = [];
      let best = 0;
      for (const [group, shared] of overlap) {
        const smaller = Math.min(group.terms.size, terms.size);
        const ratio = shared.length / smaller;
        const strongSingle = shared.length === 1 && smaller <= 3
          && (shared[0].length >= 4 || /^\p{Script=Han}{3,}$/u.test(shared[0]));
        if ((shared.length >= 2 || strongSingle) && ratio >= 0.3 && ratio > best) {
          match = group;
          matchedTerms = shared;
          best = ratio;
        }
      }
      if (match) {
        match.turns.push(turn);
        for (const term of matchedTerms) match.common.set(term, (match.common.get(term) || 0) + 1);
      } else {
        const group = {terms, common: new Map(), turns: [turn]};
        groups.push(group);
        for (const term of terms) {
          if (!byTerm.has(term)) byTerm.set(term, []);
          byTerm.get(term).push(group);
        }
      }
    }
    const recurring = groups.filter(group => group.turns.length > 1).map(group => {
      const label = [...group.common].sort((a, b) => b[1] - a[1] || b[0].length - a[0].length)
        .slice(0, 2).map(([term]) => term).join(' / ');
      return {label, turns: group.turns};
    });
    const single = groups.filter(group => group.turns.length === 1).flatMap(group => group.turns);
    if (single.length) recurring.push({label: '单次提及', turns: single});
    return recurring;
  }

  function live(state) {
    return current === state && state.dialog.open && !state.controller.signal.aborted;
  }

  async function api(state, path, options = {}) {
    const response = await fetch(path, {
      signal: state.controller.signal,
      method: options.method || 'GET',
      ...(options.body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(options.body)} : {}),
    });
    const result = await response.json();
    if (!response.ok || result.status === 'error') {
      throw new Error(typeof result.detail === 'string' ? result.detail : result.error || '请求失败');
    }
    return result;
  }

  function shortText(turn) {
    const text = (turn.question || turn.answers[0] || '').replace(/\s+/g, ' ').trim();
    return text.length > 74 ? text.slice(0, 74) + '…' : text;
  }

  function nodeButton(turn, selected) {
    return `<li><button type="button" class="cm-node" data-cm-turn="${turn.number}" aria-pressed="${selected === turn.number}">
      <strong>第 ${turn.number} 轮</strong><span>${escape(shortText(turn))}</span>
      ${turn.answers.length ? '' : '<small>待回应</small>'}
    </button></li>`;
  }

  function renderMap(state) {
    if (!state.session || !state.turns.length) return '<p class="cm-empty">这段对话还没有可回看的问答。</p>';
    const selected = state.turns.find(turn => turn.number === state.selected) || state.turns[0];
    const groups = state.mode === 'time' ? [{label: '按问答顺序', turns: state.turns}] : state.groups;
    return `<div class="cm-bar">
      <strong>${escape(state.session.title || '新对话')}</strong>
      <div class="cm-modes" role="group" aria-label="脑图排列">
        <button type="button" data-cm-action="topics" aria-pressed="${state.mode === 'topics'}">按主题</button>
        <button type="button" data-cm-action="time" aria-pressed="${state.mode === 'time'}">按时间</button>
      </div>
    </div>
    <div class="cm-layout">
      <ul class="cm-branches" aria-label="问答节点">
        ${groups.map(group => `<li><span class="cm-topic">${escape(group.label)}</span>
          <ul>${group.turns.map(turn => nodeButton(turn, selected.number)).join('')}</ul></li>`).join('')}
      </ul>
      <article class="cm-detail">
        <header><h3>第 ${selected.number} 轮</h3><button type="button" data-cm-action="jump">查看原对话</button></header>
        ${selected.question ? `<h4>提问</h4><p>${escape(selected.question)}</p>` : ''}
        <h4>回答</h4>
        ${selected.answers.length ? selected.answers.map(answer => `<p>${escape(answer)}</p>`).join('') : '<p>这轮还没有回复。</p>'}
      </article>
    </div>`;
  }

  function renderTaskControls(state) {
    if (!state.taskId || !state.taskTitle) return '';
    const disabled = state.mutating ? ' disabled' : '';
    return `<div class="cm-bar">
      ${state.sessions.length ? `<label>关联对话 <select id="cm-session"${disabled}>
        ${state.sessions.map(session => `<option value="${escape(session.id)}"${session.id === state.sessionId ? ' selected' : ''}>${escape(session.title || '新对话')}</option>`).join('')}
      </select></label>` : '<span>暂无关联对话</span>'}
      <div class="cm-actions">
        <button type="button" data-cm-action="new"${disabled}>新建关联对话</button>
        <button type="button" data-cm-action="choose" aria-expanded="${state.choosing}"${disabled}>关联已有对话</button>
        ${state.sessionId ? `<button type="button" data-cm-action="unlink"${disabled}>取消关联</button>` : ''}
      </div>
    </div>
    ${state.choosing ? `<div class="cm-choose">
      <form data-cm-form="search">
        <label>搜索对话 <input name="query" type="search" value="${escape(state.query)}"></label>
        <button type="submit"${disabled}>搜索</button>
      </form>
      ${state.choices.length ? `<label>选择对话 <select id="cm-choice">
        ${state.choices.map(session => `<option value="${escape(session.id)}">${escape(session.title || '新对话')}</option>`).join('')}
      </select></label><button type="button" data-cm-action="link"${disabled}>关联</button>` : '<p>没有找到可关联的对话。</p>'}
    </div>` : ''}`;
  }

  function render(state) {
    if (!live(state)) return;
    const title = state.taskTitle ? '对话脑图 · ' + state.taskTitle : '对话脑图';
    state.dialog.innerHTML = `<header class="cm-header"><h2 id="cm-title">${escape(title)}</h2>
      <button type="button" data-cm-action="close">关闭</button></header>
      ${renderTaskControls(state)}
      <p class="cm-status" role="status">${escape(state.message || (state.loading ? '正在读取对话…' : ''))}</p>
      ${state.loading || !state.session ? '' : renderMap(state)}`;
  }

  async function loadSession(state, sessionId) {
    const sequence = ++state.load;
    state.sessionId = sessionId;
    state.session = null;
    state.loading = Boolean(sessionId);
    render(state);
    if (!sessionId) return;
    try {
      const data = await api(state, sessionsApi + '/' + encodeURIComponent(sessionId));
      if (!live(state) || sequence !== state.load) return;
      if (data.session?.id !== sessionId || !Array.isArray(data.session.messages)) throw new Error('会话内容无法读取');
      state.session = data.session;
      state.turns = turnsFrom(data.session.messages);
      state.groups = topicalGroups(state.turns);
      state.selected = state.turns[0]?.number;
      state.message = '';
    } catch (error) {
      if (live(state) && sequence === state.load) state.message = error.message;
    } finally {
      if (live(state) && sequence === state.load) {
        state.loading = false;
        render(state);
      }
    }
  }

  function taskPath(state) {
    return tasksApi + encodeURIComponent(state.taskId) + '/conversations';
  }

  async function loadTask(state, selected) {
    state.loading = true;
    render(state);
    const sessions = [];
    let offset = 0;
    for (;;) {
      const data = await api(state, taskPath(state) + `?limit=${pageSize}&offset=${offset}`);
      if (!live(state)) return;
      if (data.task_id !== state.taskId || typeof data.title !== 'string' || !Array.isArray(data.sessions)) {
        throw new Error('任务对话列表无法读取');
      }
      state.taskTitle = data.title;
      sessions.push(...data.sessions);
      if (!Number.isInteger(data.next_offset) || data.next_offset <= offset) break;
      offset = data.next_offset;
    }
    state.sessions = sessions;
    const sessionId = sessions.some(row => row.id === selected) ? selected : sessions[0]?.id || '';
    await loadSession(state, sessionId);
  }

  async function searchSessions(state) {
    const links = new Set(state.sessions.map(row => row.id));
    const data = await api(state, sessionsApi + '?limit=30&search=' + encodeURIComponent(state.query));
    if (!Array.isArray(data.sessions)) throw new Error('无法读取对话历史');
    state.choices = data.sessions.filter(row => typeof row.id === 'string' && !links.has(row.id));
  }

  async function openChat(state, id, index) {
    if (!id || !live(state)) return;
    if (window.Chat?.currentSession?.() !== id) {
      if (!await window.Chat?.loadSession?.(id)) throw new Error('会话未打开');
    } else {
      window.setActivity?.('chat');
    }
    if (!live(state)) return;
    state.dialog.close();
    if (Number.isInteger(index)) window.Chat?.jumpToMessage?.(index);
  }

  async function run(state, operation) {
    if (!live(state) || state.mutating) return;
    state.mutating = true;
    state.message = '';
    render(state);
    try {
      await operation();
    } catch (error) {
      if (live(state)) state.message = error.message;
    } finally {
      if (live(state)) {
        state.mutating = false;
        state.loading = false;
        render(state);
      }
    }
  }

  function onClick(state, event) {
    const node = event.target.closest('[data-cm-turn]');
    if (node) {
      state.selected = Number(node.dataset.cmTurn);
      render(state);
      state.dialog.querySelector(`[data-cm-turn="${state.selected}"]`)?.focus?.();
      return;
    }
    const button = event.target.closest('[data-cm-action]');
    if (!button) return;
    const action = button.dataset.cmAction;
    if (action === 'close') return state.dialog.close();
    if (action === 'topics' || action === 'time') {
      state.mode = action;
      render(state);
      state.dialog.querySelector(`[data-cm-action="${action}"]`)?.focus?.();
      return;
    }
    if (action === 'choose') {
      state.choosing = !state.choosing;
      return state.choosing ? run(state, () => searchSessions(state)) : render(state);
    }
    if (action === 'jump') {
      const turn = state.turns.find(row => row.number === state.selected);
      return run(state, () => openChat(state, state.sessionId, turn?.index));
    }
    if (action === 'new') return run(state, async () => {
      const body = {request_id: state.requestId ||= crypto.randomUUID().replaceAll('-', '')};
      if (state.projectId) body.project_id = state.projectId;
      const data = await api(state, taskPath(state), {method: 'POST', body});
      if (!data.session?.id) throw new Error('任务对话未创建');
      await openChat(state, data.session.id);
    });
    if (action === 'link') {
      const id = state.dialog.querySelector('#cm-choice')?.value;
      if (!id) return;
      return run(state, async () => {
        await api(state, taskPath(state) + '/' + encodeURIComponent(id), {method: 'PUT'});
        state.choosing = false;
        await loadTask(state, id);
      });
    }
    if (action === 'unlink' && state.sessionId) return run(state, async () => {
      await api(state, taskPath(state) + '/' + encodeURIComponent(state.sessionId), {method: 'DELETE'});
      await loadTask(state);
    });
  }

  function open(options) {
    if (current?.dialog.open) return;
    const dialog = document.createElement('dialog');
    dialog.className = 'cm-dialog';
    dialog.setAttribute('aria-labelledby', 'cm-title');
    const opener = document.activeElement;
    const state = {
      dialog, ...options, controller: new AbortController(), mode: 'topics', load: 0, loading: true,
      taskTitle: '', session: null, sessions: [], turns: [], groups: [], choices: [], query: '', message: '',
    };
    current = state;
    dialog.addEventListener('click', event => onClick(state, event));
    dialog.addEventListener('change', event => {
      if (event.target.id === 'cm-session') {
        const sessionId = event.target.value;
        void run(state, () => loadSession(state, sessionId));
      }
    });
    dialog.addEventListener('submit', event => {
      event.preventDefault();
      state.query = event.target.elements.query.value.trim();
      return run(state, () => searchSessions(state));
    });
    dialog.addEventListener('close', () => {
      state.controller.abort();
      if (current === state) current = null;
      dialog.remove();
      opener?.focus?.();
    }, {once: true});
    document.body.appendChild(dialog);
    dialog.showModal();
    return run(state, () => state.taskId ? loadTask(state) : loadSession(state, state.sessionId));
  }

  window.ConversationMap = {
    openSession(sessionId = window.Chat?.currentSession?.()) {
      if (!sessionId) return window.Chat?.toast?.('先开始或打开一段对话，再查看脑图。', 'info');
      return open({sessionId});
    },
    openTask(taskId, {projectId = ''} = {}) {
      if (!taskId) return;
      return open({taskId, projectId});
    },
  };
})();
