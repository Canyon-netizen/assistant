/* C-023-2：回复证据核查。模型文本只通过 textContent 渲染。 */
(function () {
  'use strict';
  const labels = { supported: '模型建议：片段支持', contradicted: '模型建议：片段矛盾',
    insufficient: '模型建议：证据不足', non_claim: '模型建议：非事实断言', unknown: '未能核查' };

  function textNode(tag, text, parent) {
    const node = document.createElement(tag);
    node.textContent = String(text || '');
    if (parent) parent.appendChild(node);
    return node;
  }
  function showScope(entry, parent) {
    const scope = entry.scope_review;
    if (!scope || scope.version !== 1 || scope.state !== 'pending' || scope.meaning_verified !== false) return;
    textNode('p', '限定范围：待核实。字面差异本身不证明语义错误。', parent);
    if (entry.model_verdict === 'supported') textNode('p', '原模型建议：片段支持；尚未作为句级支持结论采用。', parent);
    textNode('p', '请结合逐项建议与原文核对；下载报告可查看可重绑的限定原句。', parent);
  }
  async function request(action, body) {
    const response = await fetch('/api/chat/claim-review/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      if (['qualifier-run','qualifier-revise'].includes(action) && response.status === 404) throw new Error('当前版本不支持限定单句核查，请更新应用后重试。');
      throw new Error(typeof data.detail === 'string' ? data.detail : '核查请求失败，请重新打开会话');
    }
    return response;
  }
  async function saveReport(response, filename, identity) {
    // WKWebView会把blob链接当导航；桌面只走已有的文本落盘桥接。
    const desktop = window.pywebview;
    if (desktop) {
      const bridge = desktop.api;
      if (!bridge || typeof bridge.save_text_file !== 'function') {
        throw new Error('桌面保存接口尚未就绪，请稍后重试或更新应用。');
      }
      const uniqueName = filename.replace(/\.md$/, '-' + String(identity) + '.md');
      const result = await bridge.save_text_file(uniqueName, await response.text());
      if (!result || !result.ok || typeof result.path !== 'string' || !result.path) {
        throw new Error('报告未保存：' + ((result && result.reason) || '桌面接口没有返回保存路径'));
      }
      return '已保存到：' + result.path;
    }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = filename;
    document.body.appendChild(anchor); anchor.click();
    setTimeout(() => { anchor.remove(); URL.revokeObjectURL(url); }, 1000);
    return '已交给浏览器处理，保存位置由浏览器决定。';
  }
  function mount(host, target) {
    if (!host || !target || !target.sessionId || !Number.isInteger(target.index) || !target.message
        || target.message.role !== 'assistant' || target.message.generation_status === 'failed'
        || host.querySelector('.claim-review')) return;
    const message = target.message;
    // 深拷贝：切换会话和编辑操作不能改写这个 DOM 自己绑定的回复。
    const body = JSON.parse(JSON.stringify({ session_id: target.sessionId, index: target.index,
      expected: { content: message.content, ts: message.ts, sources: message.sources || [], message_id: message.message_id || null } }));
    const panel = document.createElement('details'); panel.className = 'claim-review';
    textNode('summary', message.claim_review ? '逐句核查证据（已有报告）' : '逐句核查证据', panel);
    textNode('p', '使用当前已配置模型比较回复与当轮保存片段，结果仅供人工复核。云端配置会发送这些候选句与片段。', panel);
    const button = textNode('button', '开始核查', panel); button.type = 'button';
    const download = textNode('button', '下载核查报告', panel); download.type = 'button'; download.hidden = true;
    const state = textNode('p', '尚未核查。打开会话不会调用模型。', panel); state.setAttribute('aria-live', 'polite');
    const resultHost = document.createElement('div'); panel.appendChild(resultHost); host.appendChild(panel);
    const revisionHost = document.createElement('div'); panel.appendChild(revisionHost);
    let sequence = 0, report = null, saved = false, loaded = false, singleButtons = [], revision = null;

    function showRevision(data, persisted) {
      revisionHost.replaceChildren(); revision = data;
      if (!data || !data.review) return;
      textNode('h4', '修订草稿（保留原答）', revisionHost);
      textNode('p', data.scope, revisionHost);
      textNode('p', persisted ? '草稿已保存。' : '草稿未保存，暂不可下载。', revisionHost);
      textNode('p', '原句：' + data.original_text, revisionHost);
      textNode('blockquote', data.proposed_text, revisionHost);
      textNode('p', '修订句复核：' + (labels[data.review.verdict] || labels.unknown), revisionHost);
      textNode('p', data.review.reason || data.review_reason, revisionHost);
      showScope(data.review, revisionHost);
      (data.review.parts || []).forEach(part => {
        textNode('p', (labels[part.verdict] || labels.unknown) + '：' + part.text, revisionHost);
        textNode('p', part.reason, revisionHost);
      });
      (data.review.evidence || []).forEach(ev => {
        textNode('p', `原文 [${ev.n}]（模型选择 ${ev.evidence_id || ''}，出处不证明支持关系）`, revisionHost);
        textNode('blockquote', ev.quote, revisionHost);
        textNode('p', `论文 ${(ev.source || {}).paper_id || '未知'} · 片段 ${(ev.source || {}).chunk_id ?? '未知'}`, revisionHost);
      });
      textNode('p', '修订与复核使用同一模型，仍需人工核对；其它段落未重新核查。', revisionHost);
      if (persisted) {
        const exportDraft = textNode('button', '下载修订草稿', revisionHost); exportDraft.type = 'button';
        exportDraft.addEventListener('click', async () => {
          if (button.disabled || revision !== data) return;
          exportDraft.disabled = true;
          try {
            const response = await request('revision-export', { ...body, revision_id: data.revision_id });
            state.textContent = await saveReport(response, 'claim-revision.md', data.revision_id);
          } catch (error) { state.textContent = error.message; }
          finally { exportDraft.disabled = false; }
        });
      }
    }

    async function reviseClaim(claimId) {
      if (button.disabled || !saved || !report) return;
      const ownSequence = ++sequence, reportId = report.report_id;
      button.disabled = true; singleButtons.forEach(b => { b.disabled = true; }); download.hidden = true;
      showRevision(null, false); state.textContent = '正在按原文生成修订草稿，然后复核修订句…';
      try {
        const data = await (await request('revise', { ...body, report_id: reportId, claim_id: claimId })).json();
        if (ownSequence !== sequence) return;
        if (data.status === 'ok') { showRevision(data.revision, true); state.textContent = '修订草稿已保存，原回答保留，请核对草稿证据。'; }
        else if (data.status === 'storage_error' && data.revision) { showRevision(data.revision, false); state.textContent = data.error; }
        else state.textContent = data.error || '未生成有效修订草稿';
      } catch (error) { if (ownSequence === sequence) state.textContent = error.message; }
      finally {
        if (ownSequence === sequence) {
          button.disabled = false; singleButtons.forEach(b => { b.disabled = false; });
          download.hidden = !saved || !report;
        }
      }
    }

    function show(data, persisted) {
      resultHost.replaceChildren(); singleButtons = []; showRevision(null, false);
      report = data; saved = persisted;
      download.hidden = !saved || !report;
      if (!report || !Array.isArray(report.entries) || !report.coverage) {
        state.textContent = '核查报告无法判读，支持关系未知'; download.hidden = true; return;
      }
      button.textContent = persisted ? '重新核查' : '核查整条回复';
      state.textContent = (persisted ? '报告已保存。' : '报告未保存。') + (report.reason || '模型建议已生成，需逐句复核。');
      textNode('p', report.scope, resultHost);
      const c = report.coverage;
      textNode('p', (c.selection ? `报告共 ${c.included} 段，含历史保留的有效模型建议 ${report.model_reviewed} 段；` : `本次处理 ${c.included} 段候选文本，模型有效返回 ${report.model_reviewed} 段；`)
        + `未处理 ${c.omitted_candidates} 段、${c.omitted_characters} 个尾部字符。`
        + (c.snippets_limited ? '来源片段受长度或总预算限制。' : ''), resultHost);
      if (c.selection) textNode('p', `本次只更新候选句 ${c.selection.claim_id}，该句有效模型建议 ${c.selection.model_reviewed ?? '未记录'} 段；其余有效绑定历史结果保留，未核查句保持未知。`, resultHost);
      textNode('p', `模型：${report.model || '未调用'} · ${report.created_at || ''} · 提示词 ${report.prompt_version || '未调用'}`, resultHost);
      report.entries.forEach(entry => {
        const item = document.createElement('details'); item.open = entry.verdict !== 'supported';
        item.className = 'claim-review-entry';
        textNode('summary', `${entry.id}. ${labels[entry.verdict] || labels.unknown}`, item);
        textNode('p', entry.text, item);
        textNode('p', entry.reason, item);
        showScope(entry, item);
        (entry.warnings || []).forEach(warning => textNode('p', warning, item));
        if (entry.prompt_version) textNode('p', `该句模型：${entry.review_model || '未记录'} · 提示词 ${entry.prompt_id || '旧报告未记录'} / ${entry.prompt_version} / ${entry.prompt_digest || '未记录'}`, item);
        const check = entry.number_check;
        if (check && typeof check === 'object') {
          textNode('p', '数值证据：' + (check.reason || '未完成核对'), item);
          textNode('p', check.scope, item);
          if (Array.isArray(check.values) && check.values.length) {
            textNode('p', '核对值：' + check.values.map(n => n.raw).join('、'), item);
          }
        } else {
          textNode('p', '数值证据未记录；可重新核查，旧报告不代表已核对数值。', item);
        }
        if (Array.isArray(entry.parts) && entry.parts.length) {
          textNode('p', '逐项模型建议（仍需核对原文支持关系）：', item);
          entry.parts.forEach((part, index) => {
            textNode('p', `${index+1}. ${labels[part.verdict] || labels.unknown}：${part.text}`, item);
            textNode('p', part.reason, item);
            textNode('p', '对应下方原文引句：' + ((part.evidence || []).join('、') || '未提供'), item);
          });
        } else textNode('p', '未记录有效逐项结果，不代表已逐项核对，可手动重新核查。', item);
        (entry.evidence || []).forEach((evidence, index) => {
          textNode('p', '引句 ' + (index+1), item);
          const candidate = evidence.quote_match === 'whitespace_candidate';
          const catalog = evidence.quote_origin === 'catalog_selection';
          textNode('p', catalog ? `原文 [${evidence.n}]（模型选择的片段 ${evidence.evidence_id || ''}，保留原字；选择不证明支持关系）` : candidate ? `原文候选 [${evidence.n}]（仅折叠ASCII空白定位，保留原字）` : `原文 [${evidence.n}]（已在提供片段中逐字定位）`, item);
          if (candidate && typeof evidence.model_quote === 'string') textNode('p', '模型返回引句（未逐字复制）：'+evidence.model_quote, item);
          textNode('blockquote', evidence.quote, item);
          const src = evidence.source || {};
          textNode('p', `${src.title || '来源'} · 论文 ${src.paper_id || src.url || '未知'} · 片段 ${src.chunk_id ?? '未知'} · ${src.section || ''}`, item);
        });
        if (Number.isInteger(entry.id) && Array.isArray(entry.citations) && entry.citations.length) {
          const single = textNode('button', '单独核查这句', item); single.type = 'button';
          single.disabled = button.disabled; singleButtons.push(single);
          single.addEventListener('click', () => runClaim(entry.id));
        }
        const cited = (message.sources || []).filter(src => (entry.citations || []).includes(src.n));
        const singlePaper = cited.length && cited.every(src => typeof src.paper_id === 'string' && src.paper_id.trim() && src.paper_id === cited[0].paper_id);
        if (persisted && message.scoped === true && singlePaper && Number.isInteger(entry.id)
            && ['insufficient', 'contradicted'].includes(entry.verdict)) {
          const revise = textNode('button', '按证据修订这句', item); revise.type = 'button';
          revise.disabled = button.disabled; singleButtons.push(revise);
          revise.addEventListener('click', () => reviseClaim(entry.id));
        }
        resultHost.appendChild(item);
      });
    }

    async function runClaim(claimId, qualifierSpan) {
      if (button.disabled) return;
      const ownSequence = ++sequence;
      button.disabled = true; singleButtons.forEach(b => { b.disabled = true; }); download.hidden = true;
      showRevision(null, false); panel.open = true; state.textContent = qualifierSpan ? '正在单独核查限定提示所在句…' : claimId === undefined ? '正在核查，等待模型返回…' : `正在单独核查候选句 ${claimId}…`;
      try {
        const data = await (await request(qualifierSpan ? 'qualifier-run' : 'run', qualifierSpan ? { ...body, qualifier_span: qualifierSpan } : claimId === undefined ? body : { ...body, claim_id: claimId })).json();
        if (ownSequence !== sequence) return;
        if (data.status === 'ok') show(data.report, true);
        else if (data.status === 'storage_error' && data.report) { show(data.report, false); state.textContent = data.error; }
        else { resultHost.replaceChildren(); report = null; saved = false; state.textContent = data.error || '核查结果未知'; }
      } catch (error) {
        if (ownSequence === sequence) { state.textContent = error.message; resultHost.replaceChildren(); report = null; saved = false; }
      } finally {
        if (ownSequence === sequence) {
          button.disabled = false; singleButtons.forEach(b => { b.disabled = false; });
          download.hidden = !saved || !report;
        }
      }
    }
    async function reviseQualifier(span) {
      if (button.disabled) return;
      const ownSequence=++sequence;button.disabled=true;singleButtons.forEach(b=>{b.disabled=true;});
      showRevision(null,false);panel.open=true;state.textContent='正在读取本条核查记录…';
      try {
        const status=await (await request('status',body)).json();
        if (!status.report || !status.report.report_id) { state.textContent='请先单独核查这句，保存报告后再生成限定草稿。'; return; }
        show(status.report,true);state.textContent='正在按原文保留限定生成草稿，再核查新句…';
        const data=await (await request('qualifier-revise',{...body,report_id:status.report.report_id,qualifier_span:Array.from(span)})).json();
        if (ownSequence!==sequence) return;
        if (data.status==='ok') { showRevision(data.revision,true);state.textContent='限定编辑草稿已保存，原答保留，请核对范围与条件。'; }
        else if (data.status==='storage_error' && data.revision) { showRevision(data.revision,false);state.textContent=data.error; }
        else state.textContent=data.error || '未生成有效限定草稿';
      } catch (error) { if (ownSequence===sequence) state.textContent=error.message; }
      finally { if (ownSequence===sequence) { button.disabled=false;singleButtons.forEach(b=>{b.disabled=false;});download.hidden=!saved || !report; } }
    }
    host._reviseQualifierSpan=span=>reviseQualifier(Array.from(span));
    host._reviewQualifierSpan = span => runClaim(undefined, Array.from(span));
    button.addEventListener('click', () => runClaim());
    download.addEventListener('click', async () => {
      if (!saved || !report) return;
      download.disabled = true;
      const reportId = report.report_id;
      try {
        const response = await request('export', { ...body, report_id: reportId });
        state.textContent = await saveReport(response, 'claim-review.md', reportId);
      } catch (error) { state.textContent = error.message; }
      finally { download.disabled = false; }
    });
    // 读取服务端已保存且绑定仍有效的报告；不信任浏览器缓存的旧消息编号。
    panel.addEventListener('toggle', () => {
      if (!panel.open || loaded || sequence !== 0) return;
      loaded = true;
      request('status', body).then(response => response.json()).then(data => {
        if (sequence === 0 && data.report) { show(data.report, true); showRevision(data.revision, true); }
        else if (sequence === 0 && data.preview) show(data.preview, false);
      }).catch(error => { if (sequence === 0) state.textContent = error.message; });
    });
    if (window.SourceVerification) window.SourceVerification.mount(host, target);
    return panel;
  }
  window.ClaimReview = { mount };
})();
