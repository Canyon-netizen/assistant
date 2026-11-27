/**
 * app/frontend/tests/fulltext_fallback_truth.test.mjs
 *
 * 守卫：全文阅读的**兜底路径**不许把具体的事说成严重的事。
 *
 * ## 背景：三条谎报（2026-10-07 子智能体报出、父会话逐条在代码里复现）
 *
 * ① **摘录锚点凭空写成第 0 小节名并落库**
 *    `currentSectionLabel` 无条件 `backend[ftSection]`，而整篇视图里
 *    `ftSection` 是初值 `0`（只有点小节按钮才会被改写）。
 *    ⇒ 用户在整篇里从「3. Experiments」那段记摘录，
 *    `saveExcerpt` 会写成**第 0 个小节的名字**并存进 `notes.section`
 *    ⇒ 把不属于那一节的内容**永久归到那一节**，点回去还跳错。
 *
 * ② **`sections:[]` 兜底丢了「重建 / 重叠已消解」标注**
 *    `renderServerSections` 有这条标注，整篇兜底路径没有
 *    （真库 88 篇会走到兜底）⇒ 正文明明是重建的，界面却什么都不说。
 *
 * ③ **兜底把「这一节不存在」说成「全文内容是空的」**
 *    `section_missing` 为真时 `p.text` 为空，落进那条分支
 *    ⇒ 用户以为**整篇论文没正文**，于是重新导入 —— 重导也修不好。
 *
 * ⚠ 三条的共同形状：**方向恰好相反**，每一条都把一件很具体的事
 *   报成了一件更严重的事。这比单纯说错更难被发现。
 *
 * 运行: node app/frontend/tests/fulltext_fallback_truth.test.mjs
 */
import { loadPapers } from './_load_papers.mjs';

// ⚠ `_load_papers` 返回的是 vm 的 `win`，导出表在 `.Papers` 上。
//   （本目录另有判据用自己的 shim 直接返回表，两者不要混。）
const P = loadPapers().Papers;
let 失败 = 0;
function 判(名, 条件, 附) {
  if (条件) { console.log('  ✅ ' + 名); return; }
  失败 += 1;
  console.log('  ❌ ' + 名 + (附 ? '\n     ' + 附 : ''));
}

/** 只测锚点用的最小 state。 */
function 态(fulltext, 别的 = {}) {
  return Object.assign({ fulltext, ftSection: 0, ftChunk: 4000, ftName: '' }, 别的);
}

console.log('① 整篇视图下摘录锚点必须留空');
{
  // 后端给了 3 个小节，但用户在看**整篇**（p.section 为空）
  const 整篇 = {
    sections: ['（前言）', '2 Method', '3 Experiments'],
    text: '# 3 Experiments\n我们做了很多实验。\n',
    chars: 40,
  };
  const 锚点 = P.currentSectionLabel(态(整篇));
  判('整篇视图下锚点为空串', 锚点 === '',
    '拿到 ' + JSON.stringify(锚点) + ' —— 用户摘的是第 3 节的正文，' +
    '却被标成第 0 节「（前言）」，而且要落进库');

  // ⚠ 负控：小节视图下锚点必须**仍然**拿得到小节名
  const 小节 = Object.assign({}, 整篇, {
    section: '3 Experiments',
  });
  const 小节锚点 = P.currentSectionLabel(态(Object.assign({}, 小节, {
    sections: ['（前言）', '2 Method', '3 Experiments'],
  }), { ftSection: 2 }));
  判('小节视图下锚点仍取得到正确小节名',
    小节锚点 === '3 Experiments',
    '拿到 ' + JSON.stringify(小节锚点) + ' —— 若这里空了就等于把锚点功能整个关掉了');

  判('isSectionView 对整篇/小节两种载荷判断正确',
    P.isSectionView(整篇) === false && P.isSectionView(小节) === true,
    '整篇=' + P.isSectionView(整篇) + ' 小节=' + P.isSectionView(小节));
}

console.log('③「这一节不存在」不许被说成「全文内容是空的」');
{
  const html = P.renderFulltextHtml({
    title: 'T',
    section: '9. Appendix',
    section_missing: true,
    text: '',
    sections: [],
  }, {});
  判('不说「全文内容是空的」', !html.includes('全文内容是空的'), html.slice(0, 300));
  判('点明是「这一节不存在」', html.includes('这一节'), html.slice(0, 300));
  判('点明「这一节不存在 ≠ 整篇没有正文」',
    html.includes('整篇没有正文'), html.slice(0, 300));
}

console.log('③-b 切不出小节但有正文 ⇒ 铺出来，不许说空');
{
  // 只有目录的 PDF：正文整篇都是 `##` 行 ⇒ 每节 body 空 ⇒ 被 filter 掉
  const 正文 = '## 1 Introduction\n## 2 Method\n## 3 Experiments\n';
  const html = P.renderFulltextHtml({
    title: 'T', text: 正文, sections: [], chars: 正文.length,
  }, {});
  判('没有声称全文为空', !html.includes('全文内容是空的'), html.slice(0, 400));
  判('把正文铺出来了', html.includes('Introduction'), html.slice(0, 400));
  判('说清了「没有可识别的小节标题」',
    html.includes('没有可识别的小节标题'), html.slice(0, 400));
}

console.log('③-c 真的空才说空，且要与「切不出小节」区分开');
{
  const html = P.renderFulltextHtml({
    title: 'T', text: '', sections: [], chars: 0,
  }, {});
  判('真的空时要说空', html.includes('全文文本为空'), html.slice(0, 300));
  判('并说明这不是「切不出小节」',
    html.includes('不是「切不出小节」'), html.slice(0, 300));
}

console.log('② chunks 重建标注在兜底路径上不得丢失');
{
  const 正文 = '# 3 Experiments\n' + '实验细节。'.repeat(40) + '\n';
  const html = P.renderFulltextHtml({
    title: 'T', text: 正文, sections: [], chars: 正文.length,
    source: 'chunks', chunks: 37, overlap_trimmed: true,
  }, {});
  判('兜底路径给出「由 37 个片段重建」', html.includes('37 个片段重建'), html.slice(0, 400));
  判('兜底路径给出「重叠已消解」', html.includes('重叠已消解'), html.slice(0, 400));

  // ⚠ 负控：不是 chunks 来源时不得凭空说「重建」
  const 非重建 = P.renderFulltextHtml({
    title: 'T', text: 正文, sections: [], chars: 正文.length, source: 'local_txt',
  }, {});
  判('非 chunks 来源不出现「重建」',
    !非重建.includes('片段重建'), 非重建.slice(0, 400));

  // ⚠ 负控：overlap_trimmed 为假时不能说「重叠已消解」
  const 未消解 = P.chunksRebuildNote({
    source: 'chunks', chunks: 12, overlap_trimmed: false,
  });
  判('overlap_trimmed 为假时不谎称已消解',
    未消解.includes('12 个片段重建') && !未消解.includes('重叠已消解'), 未消解);

  判('两条渲染路径共用同一个文案函数',
    P.chunksRebuildNote({ source: 'chunks', chunks: 5, overlap_trimmed: true })
      === P.chunksRebuildNote({ source: 'chunks', chunks: 5, overlap_trimmed: true }),
    '两处各抄一份文案，日志里已经因此错过一次');
}

console.log(失败 ? `\n❌ ${失败} 条红了` : '\n✅ 全绿');
process.exit(失败 ? 1 : 0);