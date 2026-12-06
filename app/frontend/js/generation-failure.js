/* A-039-3：失败/未完成记录；仅显式点击重发，不在恢复历史时请求模型。 */
(function () {
  'use strict';
  function node(tag, text, parent) {
    const item = document.createElement(tag); item.textContent = String(text || '');
    parent.appendChild(item); return item;
  }
  const emptyReply = '本次未生成回答。问题和检索资料已保存，请检查当前模型后手动重试。';
  const diagnostics = '.web-search-skip, .web-search-block, .personal-memory-status, .generation-provenance';

  function placePanel(host, panel, message) {
    const content = host.querySelector('.message-content');
    if (message.generation_status === 'failed' && content
        && (!message.content || message.content === emptyReply)) {
      host.insertBefore(panel, content);
      content.remove();
    } else {
      host.appendChild(panel);
    }
    if (message.generation_status === 'failed') {
      const items = Array.from(host.children).filter(item => item.matches(diagnostics));
      if (items.length) {
        const details = document.createElement('details');
        details.className = 'generation-failure-details';
        node('summary', '本轮详情', details);
        for (const item of items) details.appendChild(item);
        panel.appendChild(details);
      }
    }
    return panel;
  }

  function mount(host, target) {
    const message = target && target.message;
    if (!host || !message || !['failed', 'interrupted', 'truncated'].includes(message.generation_status)
        || host.querySelector('.generation-failure')) return;
    const panel = document.createElement('div'); panel.className = 'generation-failure';
    node('p', message.generation_status === 'failed' ? '未生成回复' : message.generation_status === 'truncated' ? '⚠ 达到输出上限 · 内容未完成' : '⚠ 生成中断 · 内容未完成', panel);
    node('p', message.generation_error?.message || '请检查模型设置后重试。', panel);
    const request = message.generation_request;
    if (!target.isLatest || !request || !request.user_fingerprint || !request.message) {
      node('p', '仅最新且保留原问题参数的失败记录可重发；也可编辑原问题再生成。', panel);
      return placePanel(host, panel, message);
    }
    const body = JSON.parse(JSON.stringify({session_id: target.sessionId, message: request.message,
      retry: {index: target.index, expected: {content: message.content, ts: message.ts,
        sources: message.sources || [], message_id: message.message_id || null}, expected_request: request}}));
    node('p', '重发会沿用原问题的设置，并新增一轮。'
      + (request.paper_id ? ` 论文：${request.paper_id}${request.section ? ' · ' + request.section : ''}` : ''), panel);
    const button = node('button', '按当前模型重发原问题', panel); button.type = 'button';
    button.addEventListener('click', async () => {
      if (button.disabled) return;
      if (!window.Chat || window.Chat.currentSessionId !== body.session_id || window.Chat.isStreaming) return;
      button.disabled = true;
      try {
        const accepted = await target.onRetry(body);
        if (accepted) button.textContent = '原问题已重新发送';
        else button.disabled = false;
      } catch (_) {
        node('p', '重发未完成，请重新打开会话确认。', panel); button.disabled = false;
      }
    });
    return placePanel(host, panel, message);
  }
  window.GenerationFailure = {mount};
})();
