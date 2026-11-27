/* A-039-3：失败/未完成记录；仅显式点击重发，不在恢复历史时请求模型。 */
(function () {
  'use strict';
  function node(tag, text, parent) {
    const item = document.createElement(tag); item.textContent = String(text || '');
    parent.appendChild(item); return item;
  }
  function mount(host, target) {
    const message = target && target.message;
    if (!host || !message || !['failed', 'interrupted', 'truncated'].includes(message.generation_status)
        || host.querySelector('.generation-failure')) return;
    const panel = document.createElement('div'); panel.className = 'generation-failure';
    node('p', message.generation_status === 'failed' ? '⚠ 生成失败 · 未产生回答' : message.generation_status === 'truncated' ? '⚠ 达到输出上限 · 内容未完成' : '⚠ 生成中断 · 内容未完成', panel);
    node('p', message.generation_error && message.generation_error.message, panel);
    host.appendChild(panel);
    const request = message.generation_request;
    if (!target.isLatest || !request || !request.user_fingerprint || !request.message) {
      node('p', '仅最新且保留原问题参数的失败记录可重发；也可编辑原问题再生成。', panel);
      return panel;
    }
    const body = JSON.parse(JSON.stringify({session_id: target.sessionId, message: request.message,
      retry: {index: target.index, expected: {content: message.content, ts: message.ts,
        sources: message.sources || [], message_id: message.message_id || null}, expected_request: request}}));
    node('p', '保留原论文、小节、联网与推理设置，用当前配置模型重新发送原问题。将新增一轮。'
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
    return panel;
  }
  window.GenerationFailure = {mount};
})();
