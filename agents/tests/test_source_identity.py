"""实际官方协议解析和防串用判据；所有网络在 fetch 边界受控。"""
import json
from urllib.error import HTTPError
import pytest
from agents import CitationGraph, CitationIdentityVerifier as V

DOI = '10.1234/example'
TITLE = 'Scientific A+B Evidence'

@pytest.fixture(autouse=True)
def clean_pacing():
    V._last_request.clear()
    yield
    V._last_request.clear()

class Clock:
    now = 0
    delays = None
    def __init__(self): self.delays = []
    def __call__(self): return self.now
    def sleep(self, seconds): self.delays.append(seconds); self.now += seconds

class Network:
    def __init__(self, response): self.response = response; self.calls = []; self.clock = Clock()
    def fetch(self, url, timeout, deadline):
        self.calls.append((url, timeout, deadline))
        result = self.response(url) if callable(self.response) else self.response
        if isinstance(result, Exception): raise result
        if isinstance(result, dict) and 'body' in result: return result
        return {'body': result.encode() if isinstance(result, str) else json.dumps(result).encode(), 'url': url}
    def verifier(self): return V(self.fetch, self.clock, self.clock.sleep)

def crossref(**extra):
    return {'status': 'ok', 'message': {'DOI': DOI, 'title': [TITLE], 'author': [{'given': 'Alice', 'family': 'Smith'}],
                                      'published': {'date-parts': [[2024, 1, 1]]}, **extra}}
def src(**extra):
    return {'doi': DOI, 'title_en': TITLE, 'bibliography': {'year': 2024, 'authors': ['Alice Smith']}, **extra}
def atom(identifier='1706.03762v1', title=TITLE):
    return '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/'+identifier+'</id><title>'+title+'</title><published>2017-06-12</published><author><name>Alice Smith</name></author></entry></feed>'


def test_existing_citation_graph_from_papers_is_preserved():
    graph = CitationGraph.from_papers([{'id': 'p1', 'title': 'First', 'citations': ['p2']}, {'id': 'p2', 'title': 'Second'}])
    assert graph.stats()['node_count'] == 2 and graph.stats()['edge_count'] == 1


def test_doi_exact_identity_bibliography_and_request_privacy():
    network = Network(crossref()); report = network.verifier().verify(src(snippet='Private text'), 20)
    assert report['status'] == 'matched'
    check = report['checks'][0]
    assert check['record']['provider'] == 'Crossref' and len(check['record']['response_sha256']) == 64
    assert check['authors_comparison']['status'] == check['year_comparison']['status'] == 'same'
    assert network.calls == [('https://api.crossref.org/works/10.1234%2Fexample', 4, 20)]
    assert 'Private' not in json.dumps(network.calls)


@pytest.mark.parametrize('record, expected', [(crossref(DOI='10.1234/other'), 'unknown'),
 (crossref(title=['Scientific AB Evidence']), 'needs_review'), (crossref(author=[]), 'matched'),
 (crossref(published={'date-parts': [[2023]]}), 'needs_review'), (crossref(author=[{'family': 'Other'}]), 'needs_review')])
def test_identity_title_operators_year_author_have_distinct_results(record, expected):
    report = Network(record).verifier().verify(src(), 20)
    assert report['status'] == expected
    if record['message']['DOI'] != DOI:
        assert '标识不符' in report['checks'][0]['reason'] and 'record' not in report['checks'][0]


def test_unicode_whitespace_and_case_equivalence_only():
    report = Network(crossref(title=['Ｓｃｉｅｎｔｉｆｉｃ  A+B\n evidence'])).verifier().verify(src(), 20)
    assert report['status'] == 'matched'
    assert Network(crossref(title=['Scientific A-B Evidence'])).verifier().verify(src(), 20)['status'] == 'needs_review'


def test_no_saved_title_is_record_only_and_partial_authors_never_all_verified():
    net = Network(crossref()); verifier = net.verifier()
    assert verifier.verify(src(title_en=''), 20)['checks'][0]['status'] == 'record_only'
    report = verifier.verify(src(bibliography={'authors': ['Other'], 'authors_limited': True}), 20)
    assert report['checks'][0]['authors_comparison']['status'] == 'partial'
    assert report['checks'][0]['year_comparison']['status'] == 'not_checked'
    assert len(net.calls) == 1  # 同一轮缓存。


def test_crossref_404_uses_datacite_and_identifiers_checked():
    data = {'data': {'id': DOI, 'type': 'dois', 'attributes': {'doi': DOI, 'titles': [{'title': TITLE}],
        'creators': [{'name': 'Alice Smith'}], 'publicationYear': 2024}}}
    net = Network(lambda url: HTTPError(url, 404, '', {}, None) if 'crossref' in url else data)
    report = net.verifier().verify(src(), 20)
    assert report['status'] == 'matched' and report['checks'][0]['record']['provider'] == 'DataCite'
    assert len(net.calls) == 2
    data['data']['id'] = '10.1234/other'
    assert net.verifier().verify(src(), 20)['status'] == 'unknown'


@pytest.mark.parametrize('code', [404, 429, 500])
def test_http_failure_not_absence_and_only_404_falls_back(code):
    net = Network(lambda url: HTTPError(url, code, '', {}, None))
    report = net.verifier().verify(src(), 20)
    assert report['status'] == 'unknown'
    assert len(net.calls) == (2 if code == 404 else 1)
    if code == 404: assert '不能据此断言论文不存在' in report['checks'][0]['reason']
    else: assert report['checks'][0]['http_status'] == code


@pytest.mark.parametrize('value', [None, {}, {'url': 'https://evil.test/paper'}, {'doi': 'not-doi'},
                                  {'doi': DOI, 'bibliography': {'doi': '10.1234/other'}}, {'url': 'https://doi.org:bad/10.1234/e'}])
def test_no_identifier_or_conflicts_never_network(value):
    net = Network(crossref()); report = net.verifier().verify(value, 20)
    assert report['status'] == 'unknown' and report['checks'] == [] and net.calls == []


@pytest.mark.parametrize('returned, requested, status', [('1706.03762v2', '1706.03762v1', 'unknown'),
 ('1706.03762v2', '1706.03762', 'matched'), ('1706.03763v1', '1706.03762', 'unknown')])
def test_arxiv_explicit_version_and_bare_identifiers(returned, requested, status):
    net = Network(atom(returned)); report = net.verifier().verify({'paper_id': 'arxiv:'+requested, 'title_en': TITLE}, 20)
    assert report['status'] == status and 'id_list='+requested in net.calls[0][0]


def test_arxiv_bare_id_plus_explicit_url_and_rate_limit():
    net = Network(atom()); verifier = net.verifier()
    report = verifier.verify({'paper_id': 'arxiv:1706.03762', 'url': 'https://arxiv.org/pdf/1706.03762v1.pdf', 'title_en': TITLE}, 20)
    assert report['status'] == 'matched'
    verifier.verify({'arxiv_id': '1706.03763', 'title_en': TITLE}, 20)
    assert net.clock.delays == [3.0]
    assert len(net.calls) == 2


@pytest.mark.parametrize('body', ['<!DOCTYPE feed [<!ENTITY x "evil">]><feed/>', '<html>Paper exists</html>',
                                '<feed xmlns="http://www.w3.org/2005/Atom"/>', '<broken'])
def test_arxiv_bad_atom_or_empty_never_matched(body):
    report = Network(body).verifier().verify({'arxiv_id': '1706.03762', 'title_en': TITLE}, 20)
    assert report['status'] == 'unknown'


@pytest.mark.parametrize('url, expected', [
 ('https://proceedings.mlr.press/v48/mniha16/mniha16.pdf', 'https://proceedings.mlr.press/v48/mniha16.html'),
 ('https://aclanthology.org/2024.acl-long.1.pdf', 'https://aclanthology.org/2024.acl-long.1/'),
 ('https://openaccess.thecvf.com/content/CVPR2024/papers/Example_paper.pdf', 'https://openaccess.thecvf.com/content/CVPR2024/html/Example_paper.html')])
def test_official_pdf_canonicalizes_to_paper_metadata_page(url, expected):
    html = '<meta name="citation_title" content="'+TITLE+'"><meta name="citation_author" content="Alice Smith"><meta name="citation_date" content="2024">'
    net = Network(html); report = net.verifier().verify(src(doi=None, url=url), 20)
    assert report['status'] == 'matched' and net.calls[0][0] == expected


@pytest.mark.parametrize('html', ['<title>'+TITLE+'</title>', '<meta name="citation_title" content="A"><meta name="citation_title" content="B">'])
def test_generic_web_title_or_conflicting_metadata_is_not_paper_evidence(html):
    report = Network(html).verifier().verify(src(doi=None, url='https://aclanthology.org/2024.acl-long.1/'), 20)
    assert report['status'] == 'unknown'


@pytest.mark.parametrize('response', [{'body': b'x' * (V.MAX_BYTES+1)}, {'body': b'{}', 'url': 'https://evil.test/'},
                                     {'body': b'{}', 'url': 'http://api.crossref.org/works/10.1234/example'},
                                     'not json', TimeoutError('fixture')])
def test_oversize_redirect_invalid_and_timeout_results_are_unknown(response):
    assert Network(response).verifier().verify(src(), 20)['status'] == 'unknown'


def test_deadline_stops_remaining_new_requests_with_unknown():
    net = Network(crossref()); verifier = net.verifier(); net.clock.now = 20
    assert verifier.verify(src(), 20)['status'] == 'unknown' and not net.calls
    net.clock.now = 0
    def delayed(url): net.clock.now = 21; return crossref()
    net = Network(delayed)
    assert net.verifier().verify(src(), 20)['status'] == 'unknown'


def test_redirect_handler_blocks_cross_domain_before_following(monkeypatch):
    import urllib.request, time
    observed=[]
    class Opener:
        def __init__(self,handler): self.handler=handler
        def open(self,request,timeout):
            observed.append(request.full_url)
            # 实际 _http 安装的 handler 在发出后续请求前必须拒绝跨域。
            self.handler.redirect_request(request,None,302,'',{},'https://evil.test/')
            pytest.fail('越界重定向被放行')
    monkeypatch.setattr(urllib.request,'build_opener',lambda handler: Opener(handler))
    with pytest.raises(ValueError,match='重定向越界'):
        V()._http('https://api.crossref.org/works/10.1234/e',1,time.monotonic()+1)
    assert observed == ['https://api.crossref.org/works/10.1234/e']
