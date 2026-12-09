"""CLI固定封套可分离，失败不能偷取思考作为正文。"""
import pytest
from scripts.dev.cli_reply import parse_output,decoded_tokens,START,END
USER='原问题\n原文 [1]\n'
PREFIX='User:\n'+USER[:-1]+'\n\nAssistant:\n'


def test_final_answer_and_external_reasoning_are_separate_without_body_rewrite():
 final='中文 $q^*$ [1]。\n第二行。';reason='external model reasoning\n'
 r=parse_output(PREFIX+START+reason+END+final+'\n\n',USER)
 assert r['text']==final and r['thinking']==reason and r['thinking_chars']==len(reason)
 assert parse_output(PREFIX+final+'\n\n',USER)['thinking']==''


@pytest.mark.parametrize('raw',['wrong input','',PREFIX+START+'reason',PREFIX+END+'answer',PREFIX+START+END+'answer',PREFIX+START+'reason'+END+'',PREFIX+START+'reason'+END+'answer'+END])
def test_bad_echo_empty_answer_or_ambiguous_reasoning_is_unknown(raw):
 with pytest.raises(ValueError):parse_output(raw,USER)


def test_decoded_token_count_does_not_borrow_prompt_tokens_or_certify_completion():
 stderr='prompt eval time = 123 ms / 3000 tokens\n        eval time = 60 ms / 42 tokens\n'
 r=decoded_tokens(stderr,4096);assert r['decoded_tokens']==42 and not r['output_limit_reached'] and not r['completion_verified']
 assert decoded_tokens(stderr.replace('42 tokens','4096 tokens'),4096)['output_limit_reached']
 with pytest.raises(ValueError):decoded_tokens('truncated = 0',4096)


from scripts.dev.cli_reply import validate_observation


def test_native_finish_reason_and_byte_boundaries_are_required_for_completion():
 body='中文 [1]。';reason='external thought\n';raw=PREFIX+START+reason+END+body+'\n\n'
 record=dict(final_content_bytes=len(body.encode()),reasoning_bytes=len(reason.encode()),finish_reason='stop',stream_error=False,transport_error=False)
 r=validate_observation(raw,USER,record);assert r['text']==body and r['thinking']==reason and r['completion_observed']
 assert not validate_observation(raw,USER,dict(record,finish_reason=None))['completion_observed']
 assert validate_observation(raw,USER,dict(record,finish_reason='length'))['truncated']
 for changed in [dict(record,final_content_bytes=1),dict(record,reasoning_bytes=1)]:
  with pytest.raises(ValueError):validate_observation(raw,USER,changed)
