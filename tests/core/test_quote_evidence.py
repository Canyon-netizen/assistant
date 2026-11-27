"""只折ASCII空白的唯一原窗候选；数字/符号/控制/歧义不修复。"""
import pytest
from core.quote_evidence import locate_quote

QUOTE='Accuracy was 12% on the held-out dataset.'

def test_exact_quote_preserves_native_span_and_has_no_alternative_model_quote():
 raw='😀 '+QUOTE;found=locate_quote(raw,QUOTE)
 assert found==dict(quote=QUOTE,quote_span=[2,2+len(QUOTE)],quote_match='exact')

@pytest.mark.parametrize('gap',['\n','\r\n','\t','    ',' \n  '])
def test_only_ascii_whitespace_recovers_unique_original_characters(gap):
 raw='😀 Accuracy'+gap+'was 12% on the held-out dataset.';found=locate_quote(raw,QUOTE)
 assert found and found['quote_match']=='whitespace_candidate' and found['model_quote']==QUOTE
 a,b=found['quote_span'];assert a==2 and raw[a:b]==found['quote'] and gap in found['quote']

@pytest.mark.parametrize('source',[QUOTE.replace('12','99'),QUOTE.upper(),QUOTE.replace('12%','12％'),QUOTE.replace('held-out','held out'),QUOTE.replace('was','wa\x00s'),QUOTE.replace('Accuracy was','Accuracy\u00a0was')])
def test_other_character_changes_are_not_original_quote_candidates(source):
 assert locate_quote(source,QUOTE) is None

@pytest.mark.parametrize('raw',[QUOTE+' '+QUOTE,QUOTE.replace(' was','\nwas')+' '+QUOTE.replace(' was','\twas')])
def test_multiple_original_windows_never_select_first_as_unique(raw):
 assert locate_quote(raw,QUOTE) is None

@pytest.mark.parametrize('raw,quote',[(QUOTE,'short'),('x'*4001,QUOTE),(QUOTE,'x'*801),(None,QUOTE)])
def test_invalid_or_over_budget_never_recovers_outside_sent_source(raw,quote):
 assert locate_quote(raw,quote) is None
