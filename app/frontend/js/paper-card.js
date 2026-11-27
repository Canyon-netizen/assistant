/* 共用论文卡片：只呈现已有元数据，不把精排分数当作阅读依据。 */
(function () {
  'use strict';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const text=x=>typeof x==='string'?x:'';
  const DEPTH={abstract_only:'只读了摘要',body:'读了正文',verified:'核对了正文、表格和附录'};
  function html(paper,opts={}) {
    const p=paper&&typeof paper==='object'&&!Array.isArray(paper)?paper:{};
    opts=opts||{};
    const title=text(p.title).trim()||'这条记录缺少标题',id=text(p.id);
    const plain=id.replace(/^arxiv:/i,'');
    const number=/^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?\/\d{7})(?:v\d+)?$/i.test(plain)?'arXiv:'+plain:id;
    const url=text(p.url).trim();
    const linked=/^https?:\/\/[^\s]+$/i.test(url)?'<a href="'+esc(url)+'" rel="noopener noreferrer" target="_blank">'+esc(title)+'</a>':esc(title);
    const analysis=p.analysis&&typeof p.analysis==='object'?p.analysis:{};
    const tier=p.tier==='deep'?'精读':p.tier==='quick'?'速览':!p.tier&&['高度相关','部分相关'].includes(analysis.relevance)?analysis.relevance:'';
    const day=/^(\d{4}-\d{2}-\d{2})(?:$|T|\s)/.exec(text(p.published));
    const abstract=text(p.abstract)||text(p.summary),chars=Array.from(abstract);
    return '<article class="pc-card'+(opts.compact?' pc-compact':'')+'"><div class="pc-heading"><h2>'+linked+'</h2>'
      +(tier?'<span class="pc-tier">'+esc(tier)+'</span>':'')+'</div><div class="pc-meta">'
      +(number?'<span>'+esc(number)+'</span>':'')
      +(p.version!=null&&p.version!==''?'<span>第 '+esc(String(p.version).replace(/^v/i,''))+' 版</span>':'')
      +'<span>'+(day?'首次公开 '+esc(day[1]):'日期未记录')+'</span></div>'
      +(text(p.sub)?'<p class="pc-direction">方向：'+esc(p.sub)+'</p>':'')
      +(text(analysis.why)?'<p class="pc-basis">依据：'+esc(analysis.why)+'</p>':'')
      +'<p class="pc-depth">'+esc(Object.hasOwn(DEPTH,p.reading_depth)?DEPTH[p.reading_depth]:'阅读深度未记录')+'</p>'
      +(abstract?'<details class="pc-abstract"><summary>摘要</summary><p>'+esc(chars.slice(0,600).join(''))+(chars.length>600?'（已截断）':'')+'</p></details>':'')
      +(opts.feedback?'<div class="pf-host" data-pf-paper="'+esc(id)+'"></div>':'')+'</article>';
  }
  window.PaperCard={html};
})();
