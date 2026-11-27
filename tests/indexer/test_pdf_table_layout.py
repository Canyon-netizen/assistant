"""坐标与不确定性判据，保持物理位置而非数字大小决定列。"""
from types import SimpleNamespace
import random
import pytest
from indexer.pdf_table_layout import extract_table_layout,format_layout

class Page:
    rotation=0;number=2;rect=SimpleNamespace(width=300)
    def __init__(self):
        self.words=[(180,70,220,78,'Accuracy'),(230,70,270,78,'Recall'),
                    (25,85,90,93,'Baseline'),(195,85,205,93,'17.2'),(245,85,255,93,'21.3'),
                    (25,100,65,108,'Ours'),(195,100,205,108,'19.1'),(245,100,255,108,'24.6')]
        self.blocks=[(20,130,280,142,'Table 4: Accuracy and recall.',0,0)]
        self.rules=[(20,y,280,y) for y in (60,80,110)]
    def get_text(self,kind):return self.words if kind=='words' else self.blocks
    def get_drawings(self):
        p=lambda x,y:SimpleNamespace(x=x,y=y)
        return [{'items':[('l',p(a,b),p(c,d))]} for a,b,c,d in self.rules]

def test_store_order_and_value_magnitude_do_not_define_columns():
    page=Page();data,reason=extract_table_layout(page,4)
    assert not reason and data['rows'][1]['cells'][1]['text']=='24.6'
    random.Random(42).shuffle(page.words);again,_=extract_table_layout(page,4)
    assert format_layout(again)==format_layout(data)
    page.words=[(*w[:4],'0.1' if w[4]=='24.6' else w[4]) for w in page.words]
    last,_=extract_table_layout(page,4)
    assert last['rows'][1]['cells'][1]['text']=='0.1'
    assert last['layout_verified'] is False

@pytest.mark.parametrize('kind',['rotated','duplicate_caption','no_rules','missing_header','merged_cell','stray_number','duplicate_labels','duplicate_rows','nan','word_limit','rule_limit'])
def test_ambiguous_or_unsupported_geometry_is_not_certified(kind,monkeypatch):
    import indexer.pdf_table_layout as module
    p=Page()
    if kind=='rotated':p.rotation=90
    elif kind=='duplicate_caption':p.blocks=p.blocks*2
    elif kind=='no_rules':p.rules=[]
    elif kind=='missing_header':p.words=p.words[2:]
    elif kind=='merged_cell':p.words[3]=(175,85,235,93,'17.2')
    elif kind=='stray_number':p.words.append((276,85,279,93,'99'))
    elif kind=='duplicate_labels':p.words[1]=(*p.words[1][:4],'Accuracy')
    elif kind=='duplicate_rows':p.words[5]=(*p.words[5][:4],'Baseline')
    elif kind=='nan':p.words[3]=(float('nan'),85,205,93,'17.2')
    elif kind=='word_limit':monkeypatch.setattr(module,'MAX_WORDS',2)
    else:p.rules=p.rules*30
    data,reason=extract_table_layout(p,4)
    assert data is None and reason

def test_missing_table_does_not_mean_document_absence():
    data,reason=extract_table_layout(Page(),99)
    assert data is None and reason=='caption_not_unique'

def test_multilevel_headers_require_real_span_boundaries():
    p=Page();p.words.insert(0,(214,63,235,69,'Dataset'))
    data,reason=extract_table_layout(p,4)
    assert data is None and reason=='unbounded_group_header'
    p.rules.append((175,70,275,70))
    data,reason=extract_table_layout(p,4)
    assert data and not reason and all(c['headers'][0]['text']=='Dataset' for c in data['columns'])
    assert all(c['headers'][0]['span_columns']==[1,2] and c['headers'][0]['span_x']==[175,275] for c in data['columns'])

def test_coordinate_trace_keeps_each_original_word():
    p=Page();data,_=extract_table_layout(p,4)
    for cell in [h for c in data['columns'] for h in c['headers']]+[r['label'] for r in data['rows']]+[c for r in data['rows'] for c in r['cells']]:
        assert cell['text']==' '.join(p.words[i][4] for i in cell['word_ids'])
        assert all(cell['bbox'][0]<=p.words[i][0]<=p.words[i][2]<=cell['bbox'][2] for i in cell['word_ids'])
