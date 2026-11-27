"""无分隔符数学环境的原文保真；结构诊断不是语义校验。"""
import pytest

from core.scientific_text import math_environments
from core.papertext import clean


@pytest.mark.parametrize('raw',[
    '\\begin{aligned}\nx * y &= z\\\\\nN &= 19\n\\end{aligned}',
    '\\begi n {a\nl ig n ed } x\n^{\\ star}= y * z \\end {aligned}',
    '\\begin{equation}\\begin{split}x=y\\end{split}\\end{equation}',
    '\\begin{align*}x=y\\end{align*}',
    '\\begin{equation}\nx=y\nunfinished',
])
def test_environment_bytes_survive_prose_cleaning(raw):
    got=clean('Abstract\nThe ex-\nisting method uses:\n\n'+raw+'\n\nResults.\nIt works.')
    assert raw in got['body']
    assert 'existing method' in got['body']


def test_fragmented_marker_is_preserved_and_reported():
    raw='\\begi n {a\nl ig n ed } x=y \\end{aligned}'
    regions=math_environments(raw)
    assert len(regions)==1 and regions[0].issues==('fragmented_marker',)
    assert raw[regions[0].start:regions[0].end]==raw


@pytest.mark.parametrize('raw',[
    '`\\begin{equation}x=y`',
    '```tex\n\\begin{equation}x=y\n```',
    '~~~tex\n\\begi n {aligned}x=y\n~~~',
    '\\\\begin{aligned} text',
    '\\begin{document} prose \\end{document}',
])
def test_code_escaped_commands_and_unknown_environments_are_not_formula_diagnostics(raw):
    assert not math_environments(raw)


def test_unclosed_mismatch_and_unmatched_closing_are_distinct():
    assert math_environments('\\begin{aligned}x=y')[0].issues==('unclosed_environment',)
    assert math_environments('\\end{aligned}')[0].issues==('unmatched_closing',)
    issues=math_environments('\\begin{equation}\\begin{aligned}x\\end{equation}')[0].issues
    assert set(issues)=={'mismatched_environment','unclosed_environment'}


def test_nested_formula_is_one_outer_region():
    raw='lead \\begin{equation}\\begin{aligned}x&=y\\end{aligned}\\end{equation} tail'
    region=math_environments(raw)[0]
    assert len(math_environments(raw))==1
    assert raw[region.start:region.end].startswith('\\begin{equation}')
    assert raw[region.start:region.end].endswith('\\end{equation}')



@pytest.mark.parametrize('region',[
    '$$\nx=y\n$$', '$x=y$', '\\[x=y\\]', '\\(x=y\\)',
    '\\begin{aligned}x=y\\end{aligned}',
])
def test_window_keeps_whole_formula_when_it_fits(region):
    from core.scientific_text import safe_math_window
    text='prefix '+region+' suffix'
    start=text.index(region)+1; end=min(text.index(region)+len(region)-1,start+2)
    a,b,status=safe_math_window(text,start,end,len(region)+5)
    assert text[a:b]==region and not status['omitted_regions']
    assert b-a<=len(region)+5


def test_large_formula_is_omitted_with_explicit_diagnostic():
    from core.scientific_text import safe_math_window,formula_evidence
    text='intro. $$'+('x=y '*100)+'$$ tail'
    a,b,window=safe_math_window(text,0,60,60)
    assert text[a:b]=='intro. '
    status=formula_evidence(text,a,b,window)
    assert status['state']=='needs_review' and status['issues']==['omitted_by_budget']
    assert window['omitted_regions']


def test_parameter_section_bounds_are_not_crossed_for_formula():
    from core.scientific_text import safe_math_window
    text='prefix $$ x=y $$ suffix'
    left=text.index('x=y');right=left+3
    a,b,status=safe_math_window(text,left,right,100,lower=left,upper=right)
    assert a==b and status['omitted_regions']


def test_fragmented_math_inside_delimiters_has_one_outer_diagnostic():
    from core.scientific_text import math_regions,formula_evidence
    text='$$\\begi n {aligned}x=y\\end{aligned}$$'
    assert len(math_regions(text))==1
    assert formula_evidence(text)['issues']==['fragmented_marker']


def test_currency_and_code_do_not_invent_unclosed_math_warning():
    from core.scientific_text import formula_evidence
    assert formula_evidence('The price is $5.')['state']=='not_assessed'
    assert formula_evidence('`$$ x=y`')['state']=='not_assessed'


def test_closed_delimiters_do_not_claim_valid_formula_or_no_math():
    from core.scientific_text import formula_evidence
    assert formula_evidence('$$not valid latex$$')['state']=='not_verified'
    assert formula_evidence('No explicit markers, x+y=z.')['state']=='not_assessed'



def test_parameter_window_may_move_but_prefix_reader_keeps_leading_text():
    from core.scientific_text import safe_math_window
    formula=r'\begin{aligned}N=17\end{aligned}'
    text='prefix '*20+formula+' suffix'*20
    start=text.index(formula)-40;end=start+70
    a,b,_=safe_math_window(text,start,end,70,prefer_math=True)
    assert text[a:b]==formula and b-a<=70
    a,b,state=safe_math_window(text,0,text.index(formula)+8,text.index(formula)+8)
    assert a==0 and b==text.index(formula) and state['omitted_regions']


@pytest.mark.parametrize('control',[chr(0),chr(1),chr(16),chr(127)])
def test_unmarked_math_control_characters_keep_raw_and_codepoint_offsets(control):
 from core.scientific_text import formula_evidence
 raw='🧪 Intro\nLt =\nH\nX\nwj '+control+' yt − ystar '+chr(1)+' squared\n(2)'
 state=formula_evidence(raw)
 assert state['state']=='needs_review' and 'control_characters_in_math_candidate' in state['issues']
 assert state['explicit_regions_seen']==0
 for marker in state['control_characters']:
  assert len(raw[marker['start']:marker['end']])==1
  assert marker['codepoint']==f"U+{ord(raw[marker['start']]):04X}"
 assert raw=='🧪 Intro\nLt =\nH\nX\nwj '+control+' yt − ystar '+chr(1)+' squared\n(2)'

@pytest.mark.parametrize('raw',['Ordinary prose with '+chr(0)+' and no expression.',
 '`x='+chr(0)+'y`','```text\nx='+chr(0)+'y\n```','x=y\n\tWhitespace is allowed.\fNew page.'])
def test_non_math_code_and_legitimate_whitespace_do_not_invent_damage(raw):
 from core.scientific_text import formula_evidence
 state=formula_evidence(raw)
 assert state['state']=='not_assessed' and state['issues']==[]


def test_control_outside_excerpt_does_not_mark_the_delivered_formula():
 from core.scientific_text import formula_evidence
 raw='x='+chr(0)+'y\n'+'unrelated prose '*40+'z=t\n'
 a=raw.index('z=t');state=formula_evidence(raw,a,len(raw))
 assert state['state']=='not_assessed' and state['issues']==[]


def test_closed_marked_math_control_is_reviewable_not_corrected():
 from core.scientific_text import formula_evidence
 raw='$$ '+chr(0)+' $$';state=formula_evidence(raw)
 assert state['state']=='needs_review' and state['explicit_regions_seen']==1
 assert state['control_characters'][0]['start']==3


def test_control_diagnostic_is_bounded_and_cannot_claim_all_checked():
 from core.scientific_text import formula_evidence
 state=formula_evidence('x='+chr(0)*80+'y')
 assert state['state']=='needs_review' and len(state['control_characters'])==8
 assert state['control_check_limited'] is True
