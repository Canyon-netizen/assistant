"""论文添加测试共用的手写 Atom 与假上游；不产生任何网络请求。"""
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape


def paper(arxiv_id="2610.26994v2", title="A Research Paper"):
    return {"arxiv_id": arxiv_id, "title": title, "abstract": "Research evidence. " * 40,
            "authors": ["Alice", "Bob", "Cai", "Deng", "Eve"],
            "published": "2026-10-20T12:00:00Z", "categories": ["cs.AI"],
            "arxiv_url": "https://arxiv.org/abs/" + arxiv_id}


def atom(papers):
    entries = []
    for item in papers:
        authors = "".join("<author><name>" + escape(name) + "</name></author>" for name in item["authors"])
        entries.append("<entry><id>http://arxiv.org/abs/" + escape(item["arxiv_id"]) + "</id>"
                       "<title>" + escape(item["title"]) + "</title>"
                       "<summary>" + escape(item["abstract"]) + "</summary>"
                       "<published>" + item["published"] + "</published>" + authors +
                       '<category term="cs.AI"/></entry>')
    return ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>").encode("utf-8")


class FakeLookup:
    def __init__(self):
        self.papers = [paper()]
        self.title_papers = list(self.papers)
        self.semantic_papers = []
        self.requests = []
        self.network_error = False
        self.semantic_error = False

    def get(self, url):
        self.requests.append(url)
        if self.network_error:
            raise OSError("假网络断开")
        requested = parse_qs(urlsplit(url).query)["id_list"][0]
        return atom([item for item in self.papers
                     if item["arxiv_id"] == requested or item["arxiv_id"].rsplit("v", 1)[0] == requested])

    def run(self, query, **kwargs):
        if self.network_error:
            return {"error": "假网络断开"}
        return list(self.title_papers)

    def search(self, title, limit):
        if self.semantic_error or self.network_error:
            raise OSError("假 Semantic Scholar 断开")
        return {"data": self.semantic_papers[:limit]}


def install_lookup(monkeypatch):
    from unittest.mock import Mock
    from skills.research import arxiv_search, semantic_scholar
    from app.backend import paper_add

    fake = FakeLookup()
    monkeypatch.setattr(arxiv_search, "_fetch_with_retry", fake.get)
    monkeypatch.setattr(arxiv_search, "run", fake.run)
    monkeypatch.setattr(semantic_scholar, "search", fake.search)
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_embed_decision", Mock(return_value=(False, "disabled", "测试")))
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_auto_tag_after_ingest", Mock(return_value={"state": "ok"}))
    monkeypatch.setattr(paper_add, "fetch_fulltext", Mock(return_value={"ok": False, "error": "测试无全文"}))
    return fake
