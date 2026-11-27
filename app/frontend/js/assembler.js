// app/frontend/js/assembler.js
// 组件装配器 —— 把 app/frontend/components/*.html 挂进页面
//
// 为什么需要它：
// A1~A3 的每条 spec 各交付一个**单文件组件**（<style> + 结构 + 内联 <script>），
// 但谁都没负责"把组件放上页面"。component 片段用 innerHTML 注入时，
// 其中的 <script> **不会执行**（HTML5 规范如此），于是组件里的函数全都不会存在、
// onclick 全部报 undefined。所以这里做两件事：
//   1) 取回片段 → 注入 <style> 与结构
//   2) 手工重建 <script> 元素再插入，让它们真正执行（src 版顺带去重）
//
// 加载顺序敏感：settings-shortcuts 会把内容挂进 settings 的 #tab-shortcuts，
// 所以 COMPONENTS 的顺序就是挂载顺序，不能随意调整。

(function () {
  'use strict';

  // 已经执行过的外链脚本，避免重复执行。
  // 注意：必须把"页面里本来就有的 <script src>"也预先登记进来 ——
  // 组件片段自己也可能引 js（例如 settings.html 里就有一个
  // <script src="/static/js/settings-search.js">），装配器若不认账就会二次加载，
  // 顶层 const/let 会直接抛 "Identifier has already been declared"。
  var loadedSrc = {};
  var alreadyAssembled = false;

  Array.prototype.forEach.call(document.querySelectorAll('script[src]'), function (s) {
    var v = s.getAttribute('src');
    if (v) loadedSrc[v] = true;
  });

  /** 这个 src 是否已经在页面里（含装配过程中新加的） */
  function srcPresent(src) {
    if (loadedSrc[src]) return true;
    return !!document.querySelector('script[src="' + src.replace(/"/g, '\\"') + '"]');
  }

  var COMPONENTS = [
    // 首次引导（覆盖层，最底层）
    { name: 'onboarding', file: '/static/components/onboarding.html' },
    // 设置面板（宿主，后面两个设置子组件依赖它先存在）
    { name: 'settings', file: '/static/components/settings.html' },
    // 快捷键设置（把表格填进 settings 的 #tab-shortcuts）
    { name: 'settings-shortcuts', file: '/static/components/settings-shortcuts.html' },
    // 模型管理（A-041~A-049，填进 settings 的 #tab-models）
    { name: 'model-manager', file: '/static/components/model-manager.html', target: '#tab-models' },
    { name: 'personal-memory', file: '/static/components/personal-memory.html', target: '#tab-memory' },
    // Profile
    { name: 'profile-select', file: '/static/components/profile-select.html' },
    { name: 'profile-manager', file: '/static/components/profile-manager.html' },
    // 启动日志浮层
    { name: 'startup-log', file: '/static/components/startup-log.html' },
    // 聊天侧边栏（A-031）—— 插到 main 开头，渲染在聊天区左侧
    { name: 'chat-sidebar', file: '/static/components/chat-sidebar.html', target: 'main', position: 'prepend' },
    // 运行监控面板（A-051~A-060）
    { name: 'monitor-panel', file: '/static/components/monitor-panel.html' },
    // 聊天主界面：输入框 + typing indicator（A-039/A-040）
    { name: 'chat-main', file: '/static/components/chat-main.html', target: 'section.chat' },
    // 会话内搜索条（A-033）—— 插到聊天区顶部，消息列表上方
    { name: 'chat-search', file: '/static/components/chat-search.html', target: 'section.chat', position: 'prepend' },
  ];

  /**
   * 单个组件 HTML 的加载上限。
   *
   * ⚠ 为什么必须有（2026-10-03 真机实测 + node:vm 复现）
   *   mountAllComponents() 是**串行**的：`for (...) await mountComponent(...)`。
   *   而 `assemble()` 走的是 `var mounted = await mountAllComponents();
   *   await bootAfterMount(mounted);` —— 挂载不返回，**后面那一整段就不会发生**：
   *   更新检查、环境健康徽章、首次引导弹窗、Profile 徽章全都不跑。
   *
   *   实测：某次 `fetch('/static/components/settings-shortcuts.html', {cache:'no-cache'})`
   *   既不 resolve 也不 reject，循环就停在第三个组件上，
   *   **没有报错、没有 unhandledrejection、页面上看不出任何异常**。
   *   唯一可观察的后果是环境健康徽章永远停在「… 环境检查中」。
   *
   *   ⇒ 这不是「慢」，是**静默地永久停住**。和 papers.js 那次
   *     「响应算出来了却被 gate 丢掉」是同一族：算对了、投递缺。
   *
   *   8s 的依据：本地静态文件的实测挂载耗时是 **16–37ms**（console 时间戳），
   *   8s 已经是它的 200 倍以上，正常路径永远碰不到。
   *   超时后走**既有的失败分支**（warn + 返回 false）：循环继续、
   *   bootAfterMount 照常跑 —— 失败被说出来，而不是把后面整段悄悄吃掉。
   */
  var MOUNT_TIMEOUT_MS = 8000;

  /**
   * 挂载单个组件
   * @param {{name: string, file: string}} spec
   * @returns {Promise<boolean>}
   */
  async function mountComponent(spec) {
    try {
      // 显式指定了 target 却找不到 → 跳过。
      // 以前这里是「静默 fallback 到 body」：组件内容会跑到页面最底下，
      // 对话框这类东西看着像"多出一块不明区域"，排查起来极难。
      // 页面结构对不上时，宁可明确报出来，也不要糊到 body 上。
      if (spec.target) {
        var probed = document.querySelector(spec.target);
        if (!probed) {
          console.warn('[assembler] 组件 ' + spec.name + ' 的挂载点 ' + spec.target +
                       ' 在当前页面不存在，跳过');
          return false;
        }
      }

      // ⚠ 必须带超时 + abort：没有它，一次不返回的请求会静默掐死整条启动链
      var ctrl = (typeof AbortController === 'function') ? new AbortController() : null;
      var timedOut = false;
      var timer = null;
      if (ctrl) {
        timer = setTimeout(function () { timedOut = true; ctrl.abort(); }, MOUNT_TIMEOUT_MS);
      }
      var html;
      try {
        var resp = await fetch(spec.file, {
          cache: 'no-cache',
          signal: ctrl ? ctrl.signal : undefined,
        });
        if (!resp.ok) {
          console.warn('[assembler] 组件 ' + spec.name + ' 加载失败: HTTP ' + resp.status);
          return false;
        }
        // ⚠ 读正文必须在**同一个**超时窗口内（2026-10-06 补）。
        //   原来 `clearTimeout` 写在 fetch 的 finally 里、`resp.text()` 在它**之后**，
        //   于是「响应头已经回来、正文流卡住不返回」这一段完全没有兜底 ——
        //   而它和「fetch 本身不返回」是**同一种静默停住**：
        //   mountAllComponents() 永不返回 ⇒ bootAfterMount 整段不跑 ⇒
        //   健康徽章永远停在「… 环境检查中」，页面上一个错都不报。
        //   AbortSignal 同时管辖正文流，所以把 await 挪进 try 就够了。
        html = await resp.text();
      } catch (e) {
        if (timedOut) {
          console.warn('[assembler] 组件 ' + spec.name + ' 加载超时（> ' + MOUNT_TIMEOUT_MS +
                       'ms）：' + spec.file +
                       ' —— 跳过它，但**不**中断其余组件，也不中断装配后的启动动作');
          return false;
        }
        throw e;
      } finally {
        if (timer) clearTimeout(timer);
      }

      // 用 <template> 解析：它的内容不会被渲染，<script> 也不会执行
      var tpl = document.createElement('template');
      tpl.innerHTML = html;

      var frag = tpl.content;

      // 把 <script> 先摘出来，稍后重建执行（直接 append 的话不会跑）
      var scripts = Array.prototype.slice.call(frag.querySelectorAll('script'));
      scripts.forEach(function (s) { s.parentNode && s.parentNode.removeChild(s); });

      // target 指定注入位置（CSS selector），否则追加到 body
      // position: 'prepend' 时插到目标元素开头（侧边栏要排在聊天区左边）
      var targetEl;
      if (spec.target) {
        targetEl = document.querySelector(spec.target);
      }
      if (!targetEl) {
        targetEl = document.body;
      }

      var holder = document.createElement('div');
      holder.setAttribute('data-component', spec.name);
      // 组件根不参与布局，但内部有 position:fixed 的覆盖层，所以不能用 display:none
      holder.style.cssText = 'display: contents';
      holder.appendChild(frag);
      if (spec.position === 'prepend' && targetEl.firstChild) {
        targetEl.insertBefore(holder, targetEl.firstChild);
      } else {
        targetEl.appendChild(holder);
      }

      // 重建脚本并执行
      var runner = document.createElement('div');
      scripts.forEach(function (s) {
        var copy = document.createElement('script');
        var src = s.getAttribute('src');
        if (src) {
          // 页面里已经有这个 src（index.html 引过，或前一个组件引过）→ 不重复加载
          if (srcPresent(src)) return;
          loadedSrc[src] = true;
          copy.src = src;
          copy.defer = true;
        } else {
          copy.textContent = s.textContent;
        }
        runner.appendChild(copy);
      });
      document.body.appendChild(runner);

      return true;
    } catch (e) {
      console.warn('[assembler] 组件 ' + spec.name + ' 挂载异常:', e);
      return false;
    }
  }

  /**
   * 挂载全部组件（串行：组件之间有先后依赖）
   *
   * 支持「白名单」模式：页面在加载本脚本前设置 `window.RA_MOUNT_ONLY = ['settings', ...]`，
   * 就只挂名单里的组件。
   *
   * 为什么要这个开关：components/ 是 A1~A3 那一代的组件（chat-main 的 id 是 cm-input，
   * 而现在的 index.html 已经自带一套新的内联聊天 UI，用的是 #input）——
   * 整套组件和新 UI 是两代设计。全量挂载会把旧版界面叠到新版上（两个输入框、
   * id 冲突），所以按需挂载比"全挂"更安全。
   *
   * @returns {Promise<string[]>} 成功挂载的组件名
   */
  async function mountAllComponents() {
    var ok = [];
    var only = window.RA_MOUNT_ONLY;
    var list = COMPONENTS;
    if (Array.isArray(only) && only.length) {
      list = COMPONENTS.filter(function (c) { return only.indexOf(c.name) !== -1; });
      console.log('[assembler] 白名单模式，只挂载: ' + list.map(function (c) { return c.name; }).join(', '));
    }
    for (var i = 0; i < list.length; i++) {
      // ⚠⚠⚠ 2026-10-07 真机实测：这里原来**没有** try/catch。
      //
      // 后果链条（每一环都静默）：
      //   `mountComponent` 第 137 行 `throw e`（非超时的异常会原样抛出）
      //     → 中断这个 for 循环，`mountAllComponents()` **永不返回**
      //       → `assemble()` 里的 `await` 永不继续
      //         → **`bootAfterMount()` 整段不跑** ⇒ 环境健康徽章永远停在
      //           「… 环境检查中」、更新检查不跑、首次引导不弹、Profile 徽章空
      //           → 而异常发生在 async 函数里 ⇒ 变成 unhandledrejection，
      //             页面**一个错都不打**（本机实测 console 只有挂载开始那一行）。
      //
      // ⚠ 这与本文件注释里记的「fetch 不返回 ⇒ 静默掐死启动链」是**同一族**，
      //   但那次是**不返回**（靠 MOUNT_TIMEOUT_MS 治好了），
      //   这次是**抛异常**（8s 超时完全管不到）—— 两者的补丁各修一半。
      //
      // ⚠ 「一个组件挂不上」绝不该让**其余组件**和**装配后的启动动作**全废：
      //   那是「降级优先」这个项目通则在前端的直接应用。
      try {
        var mounted = await mountComponent(list[i]);
        if (mounted) ok.push(list[i].name);
      } catch (e) {
        console.warn('[assembler] 组件 ' + list[i].name + ' 挂载抛异常，已跳过它，'
                     + '但**不**中断其余组件与启动动作:', e);
      }
    }
    return ok;
  }

  /**
   * 装配完成后的启动动作
   *
   * 全部容错：任何一项失败都只打 console，不影响页面可用。
   */
  async function bootAfterMount(mounted) {
    var tasks = [];

    // ⚠⚠ 2026-10-08 删掉 A-020 的新版本检查（这里原本是
    //     `if (typeof checkForUpdate === 'function') tasks.push(...)`）。
    //
    //     那不是容错守卫，是**掩盖功能缺失的幌子**。实测（node + vm 里
    //     加载各文件后读全局作用域）：
    //       typeof checkForUpdate        = undefined  ← 恒假
    //       typeof showHealthBadge       = function   ← 真的可达
    //       typeof renderCurrentProfile  = function   ← 真的可达
    //     `checkForUpdate` 定义在 `app/frontend/js/update.js:4`，而那个文件
    //     **没有任何页面加载它**（它是一份孤儿前端文件，见
    //     tests/repo_hygiene/test_frontend_files_are_loaded.py 的登记）⇒
    //     这个守卫从写下那天起就没让任何一行代码跑过。
    //
    //     为什么留着比删掉更坏：`typeof` 守卫的意思是「依赖可有可无，缺了
    //     就跳过」。而 A-020 的依赖**不是可有可无，是根本没有** ⇒ 守卫把
    //     「功能缺失」说成了「功能被容错掉了」，下一个人读到这里会以为
    //     更新检查在跑。
    //
    //     删它零行为变化（守卫恒假 ⇒ 前后都不调用）。
    //     若日后真要做 A-020：要**加载 update.js 并显式挂 window**，再把
    //     调用加进下面的 tasks —— 那时这个 `typeof` 守卫才有容错的意义。
    //     顺带一提：跨文件裸函数名必须挂 window（顶层 `function` 声明在
    //     经典 script 里会进全局，`async function` 顶层声明同理；被 IIFE
    //     包住的就不会）。

    // 顶栏的环境徽章（A-014）
    // ⚠ 这个守卫是真的可达：showHealthBadge 在 js/health.js:150 顶层定义，
    //   而 health.js 被 index.html 加载 ⇒ 它承担的是「万一加载失败」的容错。
    if (typeof showHealthBadge === 'function') {
      tasks.push(showHealthBadge().catch(function () {}));
    }

    // 顶栏展示当前激活 Profile（A-027）
    if (typeof renderCurrentProfile === 'function') {
      tasks.push(renderCurrentProfile().catch(function () {}));
    }

    // 引导完成状态由本机后端持久保存，不依赖浏览器 origin 或空论文库。
    if (typeof maybeOpenOnboarding === 'function') {
      tasks.push(maybeOpenOnboarding().catch(function () {}));
    }

    await Promise.allSettled(tasks);

    console.log('[assembler] 已挂载组件: ' + (mounted.join(', ') || '（无）'));
  }

  /**
   * 入口：DOM 就绪后装配（幂等 —— 重复调用不会挂第二遍）
   */
  async function assemble() {
    if (alreadyAssembled) {
      console.warn('[assembler] 已经装配过了，跳过重复调用');
      return [];
    }
    alreadyAssembled = true;

    // ⚠⚠ 与 `mountAllComponents` 的循环同一族：**入口也必须有兜底**。
    //   否则 `bootAfterMount()` 自己抛异常时，下面那句 `ra:assembled`
    //   事件也发不出去 ⇒ 所有靠它重试绑定的模块（chat.js 的 Enter 发送、
    //   chat-search 的搜索框等）**永远不会绑定**，
    //   而页面看起来一切正常 —— 症状是「按了没反应」，最难查的那种。
    var mounted = [];
    try {
      mounted = await mountAllComponents();
      await bootAfterMount(mounted);
    } catch (e) {
      console.error('[assembler] 装配过程抛异常；仍会继续派发 ra:assembled，'
                    + '否则依赖它的模块永远绑不上:', e);
    }

    // 通知各模块：组件已挂好，可以绑定事件/初始化了
    // （chat.js 的 Enter 发送、chat-search 的搜索框等都靠这个事件重试绑定）
    try {
      document.dispatchEvent(new CustomEvent('ra:assembled', { detail: { mounted: mounted } }));
    } catch (e) {
      console.warn('[assembler] ra:assembled 派发失败:', e);
    }

    return mounted;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', assemble);
  } else {
    assemble();
  }

  // 暴露给调试/手动重挂载用
  window.RAAssembler = {
    mount: mountComponent,
    mountAll: mountAllComponents,
    components: COMPONENTS,
  };
})();
