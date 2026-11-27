"""app.frontend.js.multi_window — 多窗口前端协调。

前端 JS 模块：处理多窗口通信、Tab 切换、拖拽等功能。
"""
from __future__ import annotations
from pathlib import Path

# 前端 JS 文件路径
_JS_PATH = Path(__file__).resolve().parents[2] / "frontend" / "js" / "multi_window.js"

# JS 内容（供后端注入或独立文件使用）
JS_CONTENT = '''// multi_window.js — 多窗口前端协调
(function() {
  'use strict';

  // 窗口管理器
  const WindowManager = {
    windows: new Map(),
    currentWindowId: null,

    // 初始化
    init: function() {
      this.currentWindowId = this.getWindowId();
      this.setupMessageListener();
      console.log('[multi_window] initialized, window_id:', this.currentWindowId);
    },

    // 获取窗口 ID
    getWindowId: function() {
      const params = new URLSearchParams(window.location.search);
      return params.get('window') || 'main';
    },

    // 打开新窗口
    openWindow: function(url, options) {
      const windowId = 'win-' + Date.now();
      const defaultOptions = 'width=800,height=600,resizable=yes,scrollbars=yes';
      const fullOptions = options ? defaultOptions + ',' + options : defaultOptions;
      const fullUrl = url + (url.includes('?') ? '&' : '?') + 'window=' + windowId;
      window.open(fullUrl, windowId, fullOptions);
      return windowId;
    },

    // 跨窗口通信 — 发送消息
    postMessage: function(targetWindowId, message) {
      const messageData = {
        from: this.currentWindowId,
        to: targetWindowId,
        payload: message,
        timestamp: Date.now()
      };
      // 使用 localStorage 作为消息中转（跨窗口通信）
      const channel = 'multi_window_' + targetWindowId;
      localStorage.setItem(channel, JSON.stringify(messageData));
      // 触发 storage 事件
      localStorage.removeItem(channel);
    },

    // 跨窗口通信 — 监听消息
    setupMessageListener: function() {
      window.addEventListener('storage', (e) => {
        if (e.key && e.key.startsWith('multi_window_')) {
          try {
            const data = JSON.parse(e.newValue);
            if (data && data.to === this.currentWindowId) {
              this.handleMessage(data);
            }
          } catch (err) {
            console.error('[multi_window] parse message error:', err);
          }
        }
      });
    },

    // 处理收到的消息
    handleMessage: function(data) {
      console.log('[multi_window] received:', data);
      // 触发自定义事件
      const event = new CustomEvent('windowmessage', { detail: data });
      window.dispatchEvent(event);
    },

    // 关闭当前窗口
    closeWindow: function() {
      window.close();
    },

    // 最小化到托盘
    minimizeToTray: function() {
      if (window.__API__) {
        window.__API__.post('/api/window/minimize-to-tray', {});
      }
    }
  };

  // Tab 管理器
  const TabManager = {
    tabs: [],
    activeTabId: null,

    // 初始化
    init: function() {
      this.loadTabs();
      this.setupDragDrop();
    },

    // 加载 Tab 状态
    loadTabs: function() {
      const saved = localStorage.getItem('tabs');
      if (saved) {
        try {
          this.tabs = JSON.parse(saved);
          this.activeTabId = localStorage.getItem('activeTabId');
        } catch (e) {
          this.tabs = [];
        }
      }
      if (!this.tabs.length) {
        this.createTab('chat-1', '对话 1');
      }
    },

    // 保存 Tab 状态
    saveTabs: function() {
      localStorage.setItem('tabs', JSON.stringify(this.tabs));
      if (this.activeTabId) {
        localStorage.setItem('activeTabId', this.activeTabId);
      }
    },

    // 创建新 Tab
    createTab: function(id, title) {
      const tab = { id: id || 'tab-' + Date.now(), title: title || '新对话', active: false };
      this.tabs.push(tab);
      this.activateTab(tab.id);
      this.render();
      this.saveTabs();
      return tab.id;
    },

    // 激活 Tab
    activateTab: function(tabId) {
      this.tabs.forEach(t => t.active = (t.id === tabId));
      this.activeTabId = tabId;
      this.saveTabs();
      this.render();
      // 触发事件
      window.dispatchEvent(new CustomEvent('tabchange', { detail: { tabId: tabId } }));
    },

    // 关闭 Tab
    closeTab: function(tabId) {
      const index = this.tabs.findIndex(t => t.id === tabId);
      if (index === -1 || this.tabs.length <= 1) return;
      this.tabs.splice(index, 1);
      if (this.activeTabId === tabId) {
        this.activateTab(this.tabs[Math.max(0, index - 1)].id);
      }
      this.render();
      this.saveTabs();
    },

    // 渲染 Tab 栏
    render: function() {
      const tabBar = document.querySelector('.tab-bar');
      if (!tabBar) return;
      const tabsContainer = tabBar.querySelector('.tabs');
      if (!tabsContainer) return;

      tabsContainer.innerHTML = this.tabs.map(tab =>
        '<button class="tab ' + (tab.active ? 'active' : '') + '" data-tab="' + tab.id + '">' +
          '<span class="tab-title">' + tab.title + '</span>' +
          '<span class="tab-close" data-close="' + tab.id + '">&times;</span>' +
        '</button>'
      ).join('') +
      '<button class="tab add-tab" onclick="TabManager.createTab()">+</button>';

      // 绑定事件
      tabsContainer.querySelectorAll('.tab').forEach(el => {
        el.addEventListener('click', (e) => {
          if (e.target.classList.contains('tab-close')) {
            this.closeTab(e.target.dataset.close);
          } else {
            this.activateTab(el.dataset.tab);
          }
        });
      });
    },

    // 拖拽排序
    setupDragDrop: function() {
      const tabBar = document.querySelector('.tab-bar .tabs');
      if (!tabBar) return;
      let draggedTab = null;

      tabBar.addEventListener('dragstart', (e) => {
        if (e.target.classList.contains('tab')) {
          draggedTab = e.target;
          e.dataTransfer.effectAllowed = 'move';
        }
      });

      tabBar.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
      });

      tabBar.addEventListener('drop', (e) => {
        e.preventDefault();
        if (draggedTab && e.target.classList.contains('tab')) {
          const fromId = draggedTab.dataset.tab;
          const toId = e.target.dataset.tab;
          const fromIdx = this.tabs.findIndex(t => t.id === fromId);
          const toIdx = this.tabs.findIndex(t => t.id === toId);
          if (fromIdx !== -1 && toIdx !== -1) {
            const [tab] = this.tabs.splice(fromIdx, 1);
            this.tabs.splice(toIdx, 0, tab);
            this.render();
            this.saveTabs();
          }
        }
        draggedTab = null;
      });
    }
  };

  // 消息拖拽
  const MessageDrag = {
    init: function() {
      this.setupDraggable();
    },

    setupDraggable: function() {
      document.addEventListener('dragstart', (e) => {
        const msgEl = e.target.closest('.msg');
        if (msgEl) {
          const content = msgEl.querySelector('.message-body')?.textContent || '';
          e.dataTransfer.setData('text/plain', content);
          e.dataTransfer.effectAllowed = 'copy';
          msgEl.classList.add('dragging');
        }
      });

      document.addEventListener('dragend', (e) => {
        const msgEl = e.target.closest('.msg');
        if (msgEl) {
          msgEl.classList.remove('dragging');
        }
      });
    }
  };

  // 文件拖放
  const FileDrop = {
    init: function() {
      this.setupDropZone();
    },

    setupDropZone: function() {
      const dropZone = document.body;

      dropZone.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
        dropZone.classList.add('file-drag-over');
      });

      dropZone.addEventListener('dragleave', (e) => {
        dropZone.classList.remove('file-drag-over');
      });

      dropZone.addEventListener('drop', async (e) => {
        e.preventDefault();
        dropZone.classList.remove('file-drag-over');

        const files = Array.from(e.dataTransfer.files);
        if (!files.length) return;

        // 调用后端 API 上传
        for (const file of files) {
          await this.uploadFile(file);
        }
      });
    },

    uploadFile: async function(file) {
      if (!window.__API__) {
        console.error('[FileDrop] API not available');
        return;
      }

      const formData = new FormData();
      formData.append('file', file);

      try {
        const response = await window.__API__.post('/api/upload', formData);
        console.log('[FileDrop] uploaded:', response);
        // 触发文件上传完成事件
        window.dispatchEvent(new CustomEvent('fileuploaded', { detail: { file: file, response: response } }));
      } catch (err) {
        console.error('[FileDrop] upload failed:', err);
      }
    }
  };

  // 拆分视图
  const SplitView = {
    currentDirection: null,

    init: function() {
      this.direction = null;
    },

    split: function(direction) {
      const container = document.querySelector('.chat-container');
      if (!container) return;

      this.direction = direction;
      container.classList.remove('split-horizontal', 'split-vertical');
      container.classList.add('split-' + direction);

      // 创建两个 pane
      let left = container.querySelector('.split-pane.left');
      let right = container.querySelector('.split-pane.right');

      if (!left) {
        left = document.createElement('div');
        left.className = 'split-pane left';
        right = document.createElement('div');
        right.className = 'split-pane right';
        container.innerHTML = '';
        container.appendChild(left);
        container.appendChild(right);
      }

      // 创建分隔拖拽手柄
      let handle = container.querySelector('.split-handle');
      if (!handle) {
        handle = document.createElement('div');
        handle.className = 'split-handle';
        container.appendChild(handle);
        this.setupHandle(handle, direction);
      }
    },

    setupHandle: function(handle, direction) {
      let isDragging = false;
      let startPos = 0;
      let startSizes = [0, 0];

      handle.addEventListener('mousedown', (e) => {
        isDragging = true;
        startPos = direction === 'horizontal' ? e.clientX : e.clientY;
        const container = handle.parentElement;
        const panes = container.querySelectorAll('.split-pane');
        if (panes.length === 2) {
          startSizes = [
            direction === 'horizontal' ? panes[0].offsetWidth : panes[0].offsetHeight,
            direction === 'horizontal' ? panes[1].offsetWidth : panes[1].offsetHeight
          ];
        }
        document.body.style.cursor = direction === 'horizontal' ? 'col-resize' : 'row-resize';
      });

      document.addEventListener('mousemove', (e) => {
        if (!isDragging) return;
        const container = handle.parentElement;
        const panes = container.querySelectorAll('.split-pane');
        if (panes.length !== 2) return;

        const currentPos = direction === 'horizontal' ? e.clientX : e.clientY;
        const delta = currentPos - startPos;
        const total = startSizes[0] + startSizes[1];
        const ratio = (startSizes[0] + delta) / total;

        if (direction === 'horizontal') {
          panes[0].style.width = (ratio * 100) + '%';
          panes[1].style.width = ((1 - ratio) * 100) + '%';
        } else {
          panes[0].style.height = (ratio * 100) + '%';
          panes[1].style.height = ((1 - ratio) * 100) + '%';
        }
      });

      document.addEventListener('mouseup', () => {
        isDragging = false;
        document.body.style.cursor = '';
      });
    },

    close: function() {
      const container = document.querySelector('.chat-container');
      if (!container) return;
      container.classList.remove('split-horizontal', 'split-vertical');
      this.direction = null;
    }
  };

  // 导出
  window.MultiWindowManager = WindowManager;
  window.TabManager = TabManager;
  window.MessageDrag = MessageDrag;
  window.FileDrop = FileDrop;
  window.SplitView = SplitView;

  // 自动初始化
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      WindowManager.init();
      TabManager.init();
      MessageDrag.init();
      FileDrop.init();
      SplitView.init();
    });
  } else {
    WindowManager.init();
    TabManager.init();
    MessageDrag.init();
    FileDrop.init();
    SplitView.init();
  }
})();
'''


def get_js_content() -> str:
    """获取 JS 内容。"""
    return JS_CONTENT


def write_js_file() -> bool:
    """写入 JS 文件。"""
    try:
        _JS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _JS_PATH.write_text(JS_CONTENT, encoding="utf-8")
        return True
    except Exception as e:
        print(f"[multi_window.js] write failed: {e}")
        return False
