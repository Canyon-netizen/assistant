/* 速览与精读共用呈现；输入范围与提示词版本只依据 provenance。 */
(function () {
  'use strict';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const object=x=>x&&typeof x==='object'&&!Array.isArray(x);
  const unavailable=()=>'<p class="pn-unavailable">这条笔记无法显示</p>';
  const KINDS={author:'作者',judgment:'判断',suggestion:'建议'};
  function evidence(kind) {
    return kind?'<span class="pn-evidence pn-'+kind+'">【'+KINDS[kind]+'】</span>':'';
  }
  async function load(paperId,fetchFn) {
    // 老式 arXiv ID 带路径分隔符，只转义各段，不能把斜杠编码成 %2F。
    const path=String(paperId).split('/').map(encodeURIComponent).join('/');
    const response=await (fetchFn||window.fetch||fetch)('/api/paper-notes/'+path);
    const data=await response.json();
    if(!response.ok)throw Error(typeof data?.detail==='string'?data.detail:'笔记读取失败（HTTP '+response.status+'）');
    return data;
  }
  function inputNote(provenance) {
    const pairs=Object.create(null);
    for(const part of String(provenance?.note||'').split(';')) {
      const at=part.indexOf('=');if(at>=0)pairs[part.slice(0,at).trim()]=part.slice(at+1).trim();
    }
    const numeric=k=>/^\d+$/.test(pairs[k]||'');
    let line='输入范围未记录';
    if(numeric('input_chars')) {
      if(numeric('chunks')&&Number(pairs.chunks)>1)line='全文 '+pairs.input_chars+' 字，分 '+pairs.chunks+' 段解读后合并';
      else if(numeric('input_used'))line=pairs.truncated==='0'&&Number(pairs.input_used)===Number(pairs.input_chars)
        ?'读了全文，共 '+pairs.input_chars+' 字':'读了正文前 '+pairs.input_used+' 字，共 '+pairs.input_chars+' 字';
    }
    if(pairs.truncated==='1')line+='（输出被截断）';
    const sources={jina:'全文来自 jina 转换',pymupdf:'全文来自 PDF 抽取',chunks:'全文来自库内已切块的正文'};
    return line+(pairs.source?'；'+(Object.hasOwn(sources,pairs.source)?sources[pairs.source]:pairs.source):'');
  }
  function versionLabel(provenance) {
    return provenance?.version!=null&&provenance.version!==''?'提示词版本 '+provenance.version:'版本未记录';
  }
  function meta(provenance,opts) {
    return '<p class="pn-meta">'+esc(inputNote(provenance))+' · '+esc(versionLabel(provenance))
      +(Number.isSafeInteger(opts?.olderVersions)&&opts.olderVersions>0?' · 还有 '+opts.olderVersions+' 个更早的版本':'')+'</p>';
  }
  function quickHtml(contentJson,provenance,opts) {
    if(!object(contentJson))return unavailable();
    const fields=[['tldr','一句话总结'],['motivation','动机','author'],['method','方法','author'],['result','结果','author'],
      ['conclusion','结论','author'],['context','主题语境','judgment'],['contributions','贡献','author'],['follow_up_questions','追问','suggestion']];
    return '<article class="pn-note pn-quick">'+meta(provenance,opts)+fields.map(([key,label,kind])=>{
      const value=contentJson[key],list=['contributions','follow_up_questions'].includes(key);
      const values=list&&Array.isArray(value)?value.filter(x=>typeof x==='string'&&x.trim()):[];
      if(list?!values.length:typeof value!=='string'||!value.trim())return '';
      return '<section class="pn-field" data-pn-field="'+key+'"><h3>'+label+evidence(kind)+'</h3>'
        +(list?'<ul>'+values.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>':'<p>'+esc(value)+'</p>')+'</section>';
    }).join('')+'</article>';
  }
  function chapterKind(title) {
    const match=/^\s*(?:第\s*([一二三四五六七八]|\d+)\s*[章节]|([一二三四五六七八]|\d+)\s*[、.．)）:：])/.exec(title);
    if(!match)return '';
    const raw=match[1]||match[2],n=Number(raw)||'一二三四五六七八'.indexOf(raw)+1;
    return [1,2,3,4,7].includes(n)?'author':[5,6].includes(n)?'judgment':n===8?'suggestion':'';
  }
  function inline(text) {
    // 降级渲染也先转义；不解析 HTML、链接或远程资源。
    return text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g).map(part=>part.startsWith('`')&&part.endsWith('`')
      ?'<code>'+esc(part.slice(1,-1))+'</code>':part.startsWith('**')&&part.endsWith('**')
        ?'<strong>'+esc(part.slice(2,-2))+'</strong>':esc(part)).join('');
  }
  function minimalMarkdown(text) {
    const lines=text.split('\n');let html='',paragraph=[],items=[],listTag='';
    const flushParagraph=()=>{if(paragraph.length){html+='<p>'+inline(paragraph.join('\n'))+'</p>';paragraph=[];}};
    const flushList=()=>{if(items.length){html+='<'+listTag+'>'+items.join('')+'</'+listTag+'>';items=[];}};
    for(const line of lines) {
      const heading=/^(#{1,6})\s+(.+)$/.exec(line),item=/^\s*(?:([-+*])|\d+[.)])\s+(.+)$/.exec(line);
      if(item){flushParagraph();const tag=item[1]?'ul':'ol';if(listTag!==tag)flushList();listTag=tag;items.push('<li>'+inline(item[2])+'</li>');}
      else {flushList();if(heading){flushParagraph();const level=heading[1].length;html+='<h'+level+'>'+inline(heading[2])+'</h'+level+'>';}
        else if(!line.trim())flushParagraph();else paragraph.push(line);}
    }
    flushList();flushParagraph();return html;
  }
  function markdownHtml(text) {
    // 产品入口 md 自己执行转义；关闭聊天引用角标，避免把参考文献当聊天证据。
    if(typeof window.Chat?.md==='function')return window.Chat.md(text,{citations:false});
    if(typeof window.md==='function')return window.md(text,{citations:false});
    return minimalMarkdown(text);
  }
  let sequence=0;
  function deepHtml(markdown,provenance,opts) {
    if(typeof markdown!=='string')return unavailable();
    const prefix='pn-chapter-'+(++sequence)+'-',chapters=[];let preface=[],current=null,fence='';
    for(const line of markdown.replace(/\r\n?/g,'\n').split('\n')) {
      // 代码围栏内的 ## 是正文，不应变成目录章节。
      const marker=/^\s*(`{3,}|~{3,})/.exec(line);
      if(marker){if(!fence)fence=marker[1];else if(marker[1][0]===fence[0]&&marker[1].length>=fence.length)fence='';}
      const heading=!fence&&/^##\s+(.+)$/.exec(line);
      if(heading){current={title:heading[1],lines:[],id:prefix+chapters.length};chapters.push(current);}
      else (current?current.lines:preface).push(line);
    }
    return '<article class="pn-note pn-deep">'+meta(provenance,opts)
      +(chapters.length?'<nav class="pn-toc" aria-label="精读章节目录"><ol>'+chapters.map(c=>'<li><a href="#'+c.id+'">'+esc(c.title)+'</a></li>').join('')+'</ol></nav>':'')
      +markdownHtml(preface.join('\n'))+chapters.map(c=>'<section class="pn-chapter"><h2 id="'+c.id+'" tabindex="-1">'+esc(c.title)+evidence(chapterKind(c.title))+'</h2>'
        +markdownHtml(c.lines.join('\n'))+'</section>').join('')+'</article>';
  }
  window.PaperNotes={load,inputNote,versionLabel,quickHtml,deepHtml};
})();
