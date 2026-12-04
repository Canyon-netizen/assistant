(() => {
  'use strict';

  if (typeof window.RAShellRegistry !== 'undefined') return;

  const registries = {
    view: new Map(),
    studio: new Map(),
    topbar: new Map(),
    command: new Map(),
  };
  const listeners = new Set();

  function normalizeId(id) {
    return typeof id === 'string' ? id.trim() : '';
  }

  function register(kind, spec, normalizeFields) {
    const id = spec !== null && typeof spec === 'object' ? normalizeId(spec.id) : '';
    if (!id) throw new TypeError('RAShellRegistry: id must be a non-empty string');

    const order = spec.order;
    const item = {
      ...spec,
      id,
      order: Number.isFinite(order) ? order : null,
      ...normalizeFields(spec, id),
    };
    delete item._seq;

    const registry = registries[kind];
    const previous = registry.get(id);
    const replaced = previous !== undefined;
    registry.set(id, { item, seq: previous?.seq ?? registry.size });

    for (const listener of [...listeners]) {
      try {
        listener({ kind, id, item: { ...item }, replaced });
      } catch {
        // 单个订阅者的异常不影响其他订阅者。
      }
    }
    return { ...item };
  }

  function get(kind, id) {
    const entry = registries[kind].get(normalizeId(id));
    return entry ? { ...entry.item } : null;
  }

  function list(kind, field, value) {
    let entries = [...registries[kind].values()];
    if (typeof value === 'string' && value.length > 0) {
      entries = entries.filter(({ item }) => item[field] === value);
    }
    entries.sort((a, b) => {
      const orderA = a.item.order ?? Infinity;
      const orderB = b.item.order ?? Infinity;
      return orderA === orderB ? a.seq - b.seq : orderA - orderB;
    });
    return entries.map(({ item }) => ({ ...item }));
  }

  function registerShellSlot(spec) {
    return register('topbar', spec, (input, id) => ({
      elementId: String(input.elementId || ''),
      title: String(input.title || id),
      slot: String(input.slot || 'status'),
    }));
  }

  function listShellSlots(filter) {
    return list('topbar', 'slot', filter?.slot);
  }

  window.RAShellRegistry = Object.freeze({
    registerView(spec) {
      return register('view', spec, (input, id) => ({
        title: String(input.title || id),
        navId: String(input.navId || ''),
        panelId: String(input.panelId || ''),
        group: String(input.group || ''),
      }));
    },

    registerStudio(spec) {
      return register('studio', spec, (input, id) => ({
        title: String(input.title || id),
        navId: String(input.navId || ''),
        popoverId: String(input.popoverId || id),
        popoverLabel: String(input.popoverLabel || input.title || id),
        popoverGroup: String(input.popoverGroup || 'agents'),
        hasDialog: input.hasDialog !== false,
        commandId: String(input.commandId || input.popoverId || id),
        commandTitle: String(input.commandTitle || ''),
        commandKeywords: String(input.commandKeywords || ''),
        commandGroup: String(input.commandGroup || 'actions'),
      }));
    },

    registerShellSlot,
    registerTopbarItem: registerShellSlot,

    registerCommand(spec) {
      return register('command', spec, (input, id) => ({
        group: String(input.group || 'actions'),
        title: String(input.title || id),
        keywords: String(input.keywords || ''),
      }));
    },

    getView(id) {
      return get('view', id);
    },

    getStudio(id) {
      return get('studio', id);
    },

    listViews() {
      return list('view');
    },

    listStudios(filter) {
      return list('studio', 'popoverGroup', filter?.popoverGroup);
    },

    listShellSlots,
    listTopbarItems: listShellSlots,

    listCommands() {
      return list('command');
    },

    onChange(listener) {
      if (typeof listener !== 'function') {
        throw new TypeError('RAShellRegistry: listener must be a function');
      }
      listeners.add(listener);
      return function unsubscribe() {
        listeners.delete(listener);
      };
    },
  });
})();
