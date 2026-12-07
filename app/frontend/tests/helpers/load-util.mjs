import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
export const UTIL_JS = readFileSync(join(HERE, '..', '..', 'js', 'util.js'), 'utf8');

const PRESERVED_MOCKS = ['showToast', 'escapeHtml', 'notifyToast', 'fetchWithTimeout'];

/**
 * Ensure `app/frontend/js/util.js` is evaluated inside a node:vm sandbox
 * without clobbering any test-provided mocks on `sandbox` or `sandbox.window`.
 */
export function ensureUtilInContext(sandbox) {
  const ctx = vm.isContext(sandbox) ? sandbox : vm.createContext(sandbox);
  const win = ctx.window && typeof ctx.window === 'object' ? ctx.window : null;

  const savedCtx = {};
  const savedWin = {};
  for (const name of PRESERVED_MOCKS) {
    if (Object.prototype.hasOwnProperty.call(ctx, name) && ctx[name] !== undefined) {
      savedCtx[name] = ctx[name];
    }
    if (win && Object.prototype.hasOwnProperty.call(win, name) && win[name] !== undefined) {
      savedWin[name] = win[name];
    }
  }

  if (!ctx.RAUtil) {
    vm.runInContext(UTIL_JS, ctx, { filename: 'util.js' });
  }

  for (const name of Object.keys(savedCtx)) {
    ctx[name] = savedCtx[name];
  }
  if (win) {
    for (const name of ['escapeHtml', 'showToast', 'notifyToast', 'cssVar', 'fetchWithTimeout', 'formatRelativeTime', 'formatTimestamp', 'RAUtil']) {
      if (win[name] === undefined && ctx[name] !== undefined) {
        win[name] = ctx[name];
      }
    }
    for (const name of Object.keys(savedWin)) {
      win[name] = savedWin[name];
    }
  }
  return ctx;
}

/**
 * Evaluate `util.js` in a fresh minimal sandbox and return its exported helpers.
 */
export function getUtilExports() {
  const sandbox = {
    window: {},
    document: { documentElement: {} },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    setTimeout,
    clearTimeout,
    console,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  ensureUtilInContext(sandbox);
  return {
    escapeHtml: sandbox.escapeHtml,
    showToast: sandbox.showToast,
    notifyToast: sandbox.notifyToast,
    cssVar: sandbox.cssVar,
    fetchWithTimeout: sandbox.fetchWithTimeout,
    formatRelativeTime: sandbox.formatRelativeTime,
    formatTimestamp: sandbox.formatTimestamp,
    RAUtil: sandbox.RAUtil,
  };
}
