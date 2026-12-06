/* 从本机输入的步骤生成可独立使用的 SVG 流程图。 */
(() => {
  'use strict';

  function layoutSteps(text) {
    if (!text.trim()) throw new Error('请输入流程步骤。');
    if (text.length > 4000) throw new Error('流程说明最多可输入 4000 字符。');
    const rows = text.split(/\r\n?|\n/).map(row => row.trim()).filter(Boolean);
    const chains = rows.map(row => row.split(/->|→/));
    const paths = chains.every(chain => chain.length === 1) ? [rows] : chains;
    const nodes = new Map();
    const edges = [];
    for (const path of paths) {
      let previous;
      for (const part of path) {
        const label = part.trim().replace(/\s+/g, ' ');
        if (!label) throw new Error('箭头两侧都需要填写步骤名称。');
        if ([...label].length > 72) throw new Error('单个步骤名称最多可输入 72 字符。');
        if (/[\u0000-\u001f\uD800-\uDFFF\uFFFE\uFFFF]/u.test(label)) throw new Error('步骤名称中含有无效字符。');
        if (!nodes.has(label)) nodes.set(label, {label, next:new Set(), incoming:0, layer:0});
        const step = nodes.get(label);
        if (previous && !previous.next.has(step)) {
          previous.next.add(step);
          step.incoming++;
          edges.push([previous, step]);
        }
        previous = step;
      }
    }
    if (nodes.size > 36 || edges.length > 72) throw new Error('一张流程图最多支持 36 个步骤和 72 条连线。');

    const ready = [...nodes.values()].filter(step => step.incoming === 0);
    const layers = [];
    for (let i = 0; i < ready.length; i++) {
      const step = ready[i];
      (layers[step.layer] ||= []).push(step);
      for (const next of step.next) {
        next.layer = Math.max(next.layer, step.layer + 1);
        if (--next.incoming === 0) ready.push(next);
      }
    }
    if (ready.length !== nodes.size) throw new Error('流程包含循环，请将重复步骤拆成不同的步骤名称。');
    return {layers, edges};
  }

  function wrapLabel(label) {
    const characters = Array.from(label);
    const lines = [];
    for (let i = 0; i < characters.length; i += 15) {
      lines.push(characters.slice(i, i + 15).join('').trim());
    }
    return lines;
  }

  const escapeText = text => text.replace(/[&<>]/g, char => ({'&':'&amp;', '<':'&lt;', '>':'&gt;'}[char]));

  function render(text, direction) {
    const {layers, edges} = layoutSteps(text);
    const steps = layers.flat();
    steps.forEach(step => { step.lines = wrapLabel(step.label); });
    const horizontal = direction === 'LR';
    const boxWidth = 236;
    const boxHeight = 28 + 18 * Math.max(...steps.map(step => step.lines.length));
    const depthSize = horizontal ? boxWidth : boxHeight;
    const crossSize = horizontal ? boxHeight : boxWidth;
    const depthGap = 58;
    const crossGap = 24;
    const widest = Math.max(...layers.map(layer => layer.length));
    const crossBody = widest * (crossSize + crossGap) - crossGap;
    layers.forEach((layer, index) => {
      layer.forEach((step, slot) => {
        step.depthPos = 20 + index * (depthSize + depthGap);
        step.crossPos = 20 + (widest - layer.length) * (crossSize + crossGap) / 2 + slot * (crossSize + crossGap);
      });
    });

    const point = (depth, cross) => horizontal ? depth + ' ' + cross : cross + ' ' + depth;
    let side = 20 + crossBody;
    const routes = edges.map(([from, to]) => {
      const start = from.depthPos + depthSize;
      const end = to.depthPos - 4;
      const fromCross = from.crossPos + crossSize / 2;
      const toCross = to.crossPos + crossSize / 2;
      const startPoint = point(start, fromCross);
      const endPoint = point(end, toCross);
      const tip = 'M ' + endPoint + ' L ' + point(end - 8, toCross - 4) + ' L ' + point(end - 8, toCross + 4) + ' Z';
      if (to.layer === from.layer + 1) {
        const mid = (start + end) / 2;
        const line = 'M ' + startPoint + ' C ' + point(mid, fromCross) + ' ' + point(mid, toCross) + ' ' + endPoint;
        return {line, tip};
      }
      // 跨层连线从图的外侧绕行，留出中间步骤的空间。
      side += 10;
      const bendOut = start + depthGap / 3;
      const bendIn = end - depthGap / 3;
      const line = 'M ' + startPoint + ' L ' + [
        point(bendOut, fromCross), point(bendOut, side), point(bendIn, side),
        point(bendIn, toCross), endPoint,
      ].join(' L ');
      return {line, tip};
    });
    const depthExtent = 40 + layers.length * (depthSize + depthGap) - depthGap;
    const crossExtent = side + 20;
    const [width, height] = horizontal ? [depthExtent, crossExtent] : [crossExtent, depthExtent];
    const parts = [
      '<svg xmlns="http://www.w3.org/2000/svg" width="' + width + '" height="' + height + '" viewBox="0 0 ' + width + ' ' + height + '" role="img" aria-labelledby="title">',
      '<title id="title">科研流程图</title>',
      '<rect width="100%" height="100%" fill="#fff"/>',
      ...routes.map(({line, tip}) => '<g class="diagram-edge">' +
        '<path d="' + line + '" fill="none" stroke="#426783" stroke-width="1.5" stroke-linejoin="round"/>' +
        '<path d="' + tip + '" fill="#426783"/></g>'),
    ];
    for (const step of steps) {
      const [x, y] = horizontal ? [step.depthPos, step.crossPos] : [step.crossPos, step.depthPos];
      const center = x + boxWidth / 2;
      const baseline = y + (boxHeight - (step.lines.length - 1) * 18) / 2 + 5;
      parts.push('<rect x="' + x + '" y="' + y + '" width="' + boxWidth + '" height="' + boxHeight + '" rx="8" fill="#eef5fa" stroke="#426783"/>');
      parts.push('<text fill="#183047" font-family="system-ui, sans-serif" font-size="14" text-anchor="middle">' +
        step.lines.map((line, index) => '<tspan x="' + center + '" y="' + (baseline + 18 * index) + '">' + escapeText(line) + '</tspan>').join('') +
        '</text>');
    }
    return parts.join('\n') + '\n</svg>';
  }

  window.VectorDiagram = Object.freeze({render});
})();
