"""M46：正常匹配与长重复输入的本地回归。"""
import ast
from pathlib import Path
import re
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]


def pattern(path, needle):
    tree = ast.parse((ROOT / path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {'compile', 'sub', 'finditer', 'fullmatch', 'search'} and node.args:
            try:
                value = ast.literal_eval(node.args[0])
            except (ValueError, TypeError):
                continue
            if isinstance(value, str) and needle in value:
                flags = re.I if path.endswith(('search.py', 'paper_summarizer.py', 'runtime_relay_client.py')) else 0
                return re.compile(value, flags)
    raise AssertionError((path, needle))


@pytest.mark.parametrize('path,needle,good,bad', [
    ('skills/office/calendar_parse.py', '?P<params>', 'SUMMARY;LANGUAGE=en:Meeting', 'SUMMARY' + ';' * 20000),
    ('skills/research/paper_summarizer.py', '^[A-Z]', 'Jane Doe, John Roe', 'A ' * 10000 + '!'),
    ('indexer/search.py', '这(?:篇|个)|本|this', '介绍一下这篇论文', '介绍' + 'this ' * 4000 + '!x'),
    ('app/backend/chat_prejudge.py', '^(?:简单|大概|简要', '你能做什么', ' ' * 20000 + 'x'),
    ('app/backend/citation_audit.py', '^`+["“「]', '`“原文”`', '`' * 20000 + 'x'),
    ('app/backend/citation_audit.py', '(?<!\\\\)', '\\[', '\\' * 20000),
    ('core/sections.py', '^#{1,6}', '## Method', '## ' + ' ' * 20000 + 'x'),
    ('core/session_handoff.py', '/confirm', '/confirm del_123456', '/confirm ' + ' ' * 20000 + '\nx'),
    ('skills/research/citation_check.py', '(?im)', '标题: None', '\n' * 20000 + '!'),
    ('core/runtime_relay_client.py', '\\bsk-', 'api_key=secret', '-' * 20000 + '!'),
    ('app/backend/gpu_cluster_api.py', '-----(BEGIN|END)', '-----BEGIN RSA PRIVATE KEY-----', '-' * 20000),
    ('indexer/validation_scope_evidence.py', 'system\\s+', 'system prompt', 'system' + ' ' * 20000 + '!'),
    ('reading/evidence.py', '\\.(\\d+)', '.1200', '.' + '0' * 20000 + '!'),
])
def test_patterns_function_and_runtime(path, needle, good, bad):
    regex = pattern(path, needle)
    assert regex.search(good)
    start = time.perf_counter()
    (regex.match if path == 'skills/research/citation_check.py' else regex.search)(bad)
    assert time.perf_counter() - start < .05


def test_scanners_and_normalization():
    from app.backend.paper_answer_policy import _remove_quotes
    from core.citation_groups import numeric_markers
    from core.github_issues import redact_sensitive_text
    from reading.evidence import number_key
    assert _remove_quotes('a“50字”b"100字"c「200字」') == 'a b c '
    assert [m['numbers'] for m in numeric_markers('[1, 2] [3](url)')] == [[1, 2]]
    assert redact_sensitive_text('x-----BEGIN RSA PRIVATE KEY-----secret-----END RSA PRIVATE KEY-----y') == 'x[REDACTED]y'
    assert number_key('1.2300') == '1.23'
    assert number_key('1.000e3') == '1e3'
    for func, text in [(_remove_quotes, '“' * 20000), (numeric_markers, '[x]' * 5000),
                       (redact_sensitive_text, '-----BEGIN PRIVATE KEY-----' * 500),
                       (number_key, '.' + '0' * 20000 + '!')]:
        start = time.perf_counter()
        func(text)
        assert time.perf_counter() - start < .05


@pytest.mark.parametrize('path,needle', [('scripts/papers/tag_papers.py', '　-〿'), ('skills/research/arxiv_search.py', '㐀-䶿')])
def test_cjk_ranges(path, needle):
    regex = pattern(path, needle)
    assert regex.search('豈')
    assert regex.search('中文')
    assert regex.search('豈') is not None  # 常用汉字仍由统一表意文字区覆盖。
    assert not regex.search('\ua000')
    start = time.perf_counter()
    regex.search('x' * 20000)
    assert time.perf_counter() - start < .05


def test_chat_public_errors_are_static():
    source = (ROOT / 'app/backend/chat.py').read_text()
    assert 'HTTPException(409, str(exc))' not in source
    assert 'HTTPException(400, str(exc))' not in source
    assert '"error": f"保存失败: {e}"' not in source
    assert '"status": "error", "error": "保存失败，请稍后重试"' in source


def test_empty_fields_scanner_equivalence():
    from skills.research.citation_check import _strip_empty_fields
    legacy = re.compile(r'''(?im)^\s*(标题|摘要|年份|作者|正文)\s*[:：]\s*(None|null|\{\}|\[\]|''|"")?\s*$''')
    for text in ['标题: None', 'x\n\n 标题: None\n正文:', '!\n正文:\n标题: None\n x',
                 '\t\nabc正文:\n\t正文:\n[', '标题: ""', '标题: null\n实际内容']:
        assert _strip_empty_fields(text) == legacy.sub('', text)
    start = time.perf_counter()
    assert _strip_empty_fields('\n' * 20000 + '!') == '\n' * 20000 + '!'
    assert time.perf_counter() - start < .05


def test_overview_long_suffix_and_whitespace():
    regex = pattern('indexer/search.py', '这(?:篇|个)|本|this')
    for text in ['介绍' + '呢' * 20000 + 'x', '介绍' + ' ' * 20000 + 'x']:
        start = time.perf_counter()
        assert not regex.search(text)
        assert time.perf_counter() - start < .05


def test_template_refs_scanner():
    from workflows.engine import _accept_refs
    assert _accept_refs('${ a.b } ${c} ${ } ${}') == ['a', 'c', '']
    for text in ['${' * 10000, '${' + ' ' * 20000]:
        start = time.perf_counter()
        assert _accept_refs(text) == []
        assert time.perf_counter() - start < .05
