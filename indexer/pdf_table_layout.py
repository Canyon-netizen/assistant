"""水平且有边界线的 PDF 表格坐标候选；机器一致性不是语义核实。"""
from __future__ import annotations
import math
import re
import statistics

MAX_WORDS=12000
MAX_ROWS=60
MAX_COLUMNS=16
MAX_RULES=80
_VALUE=re.compile(r'^(?:[-—–]|[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:±[+-]?(?:\d+(?:\.\d*)?|\.\d+))?[%↑↓]?)$')
_CAPTION=re.compile(r'^\s*(?:Table|表)\s*([1-9]\d{0,2})\s*[:：.]',re.I)

def _finite(box):
    return len(box)==4 and all(isinstance(v,(int,float)) and math.isfinite(v) for v in box) and box[0]<box[2] and box[1]<box[3]

def _lines(drawings):
    out=[]
    for drawing in drawings:
        for item in drawing.get('items',[]):
            if item[0]!='l':continue
            p,q=item[1],item[2]
            if abs(p.y-q.y)<.7 and abs(p.x-q.x)>20:out.append((min(p.x,q.x),p.y,max(p.x,q.x),p.y))
            elif abs(p.x-q.x)<.7 and abs(p.y-q.y)>8:out.append((p.x,min(p.y,q.y),p.x,max(p.y,q.y)))
    return out

def _rows(words):
    rows=[]
    for word in sorted(words,key=lambda w:((w[1]+w[3])/2,w[0])):
        cy=(word[1]+word[3])/2
        row=next((r for r in reversed(rows[-2:]) if abs(r['y']-cy)<=2.8),None)
        if row is None:row={'y':cy,'words':[]};rows.append(row)
        row['words'].append(word)
    return [sorted(r['words'],key=lambda w:w[0]) for r in rows]

def _box(words):
    return [min(w[0] for w in words),min(w[1] for w in words),max(w[2] for w in words),max(w[3] for w in words)]

def _cell(words):
    return {'text':' '.join(w[4] for w in words),'bbox':[round(x,3) for x in _box(words)],'word_ids':[w[-1] for w in words]}

def extract_table_layout(page,number):
    """从唯一标题和真实线/词坐标组织表；不靠数字大小判断列。"""
    if page.rotation or abs(page.rect.width)<1:return None,'unsupported_rotation'
    raw=page.get_text('words')
    if len(raw)>MAX_WORDS:return None,'word_limit'
    words=[]
    for i,w in enumerate(raw):
        if len(w)<5 or not isinstance(w[4],str) or not _finite(w[:4]):return None,'invalid_words'
        words.append((*w[:5],i))
    captions=[]
    for block in page.get_text('blocks'):
        if len(block)<5 or not isinstance(block[4],str):continue
        m=_CAPTION.match(block[4])
        if m and int(m.group(1))==number:captions.append(block)
    if len(captions)!=1:return None,'caption_not_unique'
    caption=captions[0];rules=_lines(page.get_drawings())
    if len(rules)>MAX_RULES:return None,'rule_limit'
    horizontals=[r for r in rules if r[0]<r[2] and r[2]-r[0]>=max(100,page.rect.width*.25)]
    frames=[]
    for top in horizontals:
        for bottom in horizontals:
            if not 20<bottom[1]-top[1]<400 or abs(top[0]-bottom[0])>2 or abs(top[2]-bottom[2])>2:continue
            below=0<=caption[1]-bottom[1]<=35
            above=0<=top[1]-caption[3]<=35
            if not (below or above):continue
            frame=(top[0],top[1],top[2],bottom[1])
            if not frame[0]-8<=caption[0] or caption[2]>frame[2]+8:continue
            if any(len(b)>4 and isinstance(b[4],str) and _CAPTION.match(b[4]) and frame[1]<=b[1]<=frame[3] for b in page.get_text('blocks')):continue
            inside=[w for w in words if frame[0]-.8<=w[0] and w[2]<=frame[2]+.8 and frame[1]<=w[1] and w[3]<=frame[3]+.8]
            if not inside:continue
            rows=_rows(inside)
            numeric=[row for row in rows if sum(bool(_VALUE.fullmatch(w[4])) for w in row)>=2]
            if len(numeric)<2 or len(numeric)>MAX_ROWS:continue
            # 必须有非数值的行身份；只按行 y 与列 x 关联，不按分数猜测。
            if any(not any(not _VALUE.fullmatch(w[4]) for w in row) for row in numeric):continue
            frames.append((len(numeric),len(inside),frame,rows,numeric))
    if not frames:return None,'frame_not_located'
    frames.sort(key=lambda f:(f[0],f[1]),reverse=True)
    _,_,frame,rows,numeric=frames[0]
    if len(frames)>1 and frames[0][:2]==frames[1][:2] and frames[0][2]!=frames[1][2]:return None,'ambiguous_frame'
    clusters=[]
    for row_i,row in enumerate(numeric):
        for word in row:
            if not _VALUE.fullmatch(word[4]):continue
            x=(word[0]+word[2])/2
            group=next((c for c in clusters if abs(statistics.mean(c['xs'])-x)<3),None)
            if group is None:group={'xs':[],'rows':set()};clusters.append(group)
            group['xs'].append(x);group['rows'].add(row_i)
    centers=sorted(statistics.mean(c['xs']) for c in clusters if len(c['rows'])>=max(2,math.ceil(len(numeric)*.6)))
    if not 2<=len(centers)<=MAX_COLUMNS or any(b-a<12 for a,b in zip(centers,centers[1:])):return None,'unstable_columns'
    first_y=min(w[1] for row in numeric for w in row)
    headers=[row for row in rows if max(w[3] for w in row)<first_y]
    if not headers:return None,'missing_headers'
    # 最近一层列头必须逐列唯一对应，不从上层文字中心猜合并单元格。
    leaf_index=None
    for j in range(len(headers)-1,-1,-1):
        row=headers[j]
        counts=[]
        for i,x in enumerate(centers):
            left=(centers[i-1]+x)/2 if i else x-(centers[1]-x)/2
            right=(x+centers[i+1])/2 if i+1<len(centers) else x+(x-centers[i-1])/2
            counts.append(sum(left<=(w[0]+w[2])/2<right for w in row))
        if all(counts):leaf_index=j;break
    if leaf_index is None:return None,'missing_leaf_header'
    leaf=headers[leaf_index];headers=headers[:leaf_index+1];columns=[]
    for i,x in enumerate(centers):
        left=(centers[i-1]+x)/2 if i else x-(centers[1]-x)/2
        right=(x+centers[i+1])/2 if i+1<len(centers) else x+(x-centers[i-1])/2
        tokens=[w for w in leaf if left<=(w[0]+w[2])/2<right]
        if not tokens:return None,'missing_leaf_header'
        columns.append({'id':i+1,'x':round(x,3),'interval':[left,right],'headers':[_cell(tokens)]})
    if any((w[0]+w[2])/2>=columns[0]['interval'][0] and not any(c['interval'][0]<=(w[0]+w[2])/2<c['interval'][1] for c in columns) for w in leaf):return None,'unmapped_leaf_header'
    # 上层分组只由同页分隔线界定，必须覆盖连续且不重叠的数值列。
    for upper in headers[:-1]:
        header_y=statistics.mean((w[1]+w[3])/2 for w in upper)
        groups=[]
        for w in upper:
            cx=(w[0]+w[2])/2
            if cx<columns[0]['interval'][0]:continue
            horizontal=[r for r in rules if r[0]<r[2] and 0<=r[1]-w[3]<=8 and r[0]<=cx<=r[2] and r[2]-r[0]<frame[2]-frame[0]-5]
            if horizontal:
                line=min(horizontal,key=lambda r:r[1]-w[3]);a,b=line[0],line[2];basis='group_underline'
            else:
                vertical=sorted(set(r[0] for r in rules if r[0]==r[2] and r[1]<=header_y<=r[3]))
                a=max([frame[0]]+[v for v in vertical if v<cx]);b=min([frame[2]]+[v for v in vertical if v>cx])
                if a==frame[0] and b==frame[2]:return None,'unbounded_group_header'
                basis='vertical_rules_and_frame_edges'
            ids=[c['id'] for c in columns if a<c['x']<b]
            if not ids:return None,'group_without_columns'
            old=next((g for g in groups if g['ids']==ids),None)
            if old:
                if old['span']!=[a,b]:return None,'ambiguous_group_span'
                old['words'].append(w)
            else:groups.append({'ids':ids,'words':[w],'span':[a,b],'basis':basis})
        assigned=[]
        for group in groups:
            if set(assigned)&set(group['ids']):return None,'overlapping_group_header'
            assigned+=group['ids']
            for col in columns:
                if col['id'] in group['ids']:
                    col['headers'].insert(0,dict(_cell(group['words']),span_columns=group['ids'],
                        span_x=[round(x,3) for x in group['span']],boundary_basis=group['basis']))
        if groups and set(assigned)!=set(c['id'] for c in columns):return None,'incomplete_group_headers'
    names=[' / '.join(h['text'] for h in c['headers']) for c in columns]
    if len(set(names))!=len(names):return None,'ambiguous_column_labels'
    body=[]
    first_edge=columns[0]['interval'][0]
    for row in numeric:
        label=[w for w in row if w[2]<=first_edge]
        if not label:return None,'missing_row_label'
        if any(_VALUE.fullmatch(w[4]) and (w[0]+w[2])/2>=first_edge and not any(c['interval'][0]<=(w[0]+w[2])/2<c['interval'][1] for c in columns) for w in row):return None,'unmapped_numeric_cell'
        cells=[]
        for col in columns:
            values=[w for w in row if col['interval'][0]<=(w[0]+w[2])/2<col['interval'][1]]
            if len(values)!=1 or not _VALUE.fullmatch(values[0][4]):return None,'ambiguous_or_missing_cell'
            if values[0][0]<col['interval'][0]-.8 or values[0][2]>col['interval'][1]+.8:return None,'cell_crosses_columns'
            cells.append(dict(column=col['id'],**_cell(values)))
        body.append({'label':_cell(label),'cells':cells})
    if len(set(r['label']['text'] for r in body))!=len(body):return None,'duplicate_row_identity'
    return {'table':number,'page':page.number+1,'bbox':[round(x,3) for x in frame],
            'caption':caption[4].strip(),'caption_bbox':[round(x,3) for x in caption[:4]],
            'columns':columns,'rows':body,'state':'coordinate_consistent','layout_verified':False,
            'basis':'word_boxes_and_vector_rules','footnotes_state':'not_assessed'},''

def format_layout(layout):
    """机器组织的列/行文本与原文串分开；保留原单元文本。"""
    lines=[f'PDF 第 {layout["page"]} 页，表 {layout["table"]}；下列为坐标组织候选，非原文串或语义核实。',layout['caption']]
    lines += [f'C{c["id"]}: '+' / '.join(h['text'] for h in c['headers']) for c in layout['columns']]
    for row in layout['rows']:
        lines.append(row['label']['text']+' | '+' | '.join(f'C{c["column"]}={c["text"]}' for c in row['cells']))
    return '\n'.join(lines)
