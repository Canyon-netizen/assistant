"""按脚本返回数据；不发请求、不等待真实时间。"""
import threading


class StreamClient:
    model = "fake-model"

    def __init__(self, scripts, *, barrier=None):
        self.scripts = list(scripts)
        self.requests = []
        self.barrier = barrier
        self.lock = threading.Lock()

    def iter_chat_full(self, system, user, **kwargs):
        with self.lock:
            self.requests.append((system, user, kwargs))
            script = self.scripts.pop(0)
        if self.barrier is not None:
            self.barrier.wait(timeout=10)
        if isinstance(script, Exception):
            raise script
        yield {"text": "", "thinking": "内部思考", "done": False}
        for part in script.get("pieces", [script.get("text", "正文")]):
            yield {"text": part, "thinking": "", "done": False}
        yield {"text": "", "thinking": "", "done": True,
               "truncated": script.get("truncated", False), "usage": script.get("usage", {})}


class ChatClient:
    model = "fake-chat"

    def __init__(self, text="正文"):
        self.text = text
        self.requests = []

    def chat_full(self, system, user, **kwargs):
        self.requests.append((system, user, kwargs))
        return {"text": self.text, "thinking": "忽略", "truncated": True}


class FakeCaller:
    def __init__(self, results):
        self.results = list(results)
        self.requests = []

    def call(self, name, system, user, **kwargs):
        self.requests.append((name, system, user, kwargs))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return {"text": result, "truncated": False}
        return result


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, url, *, timeout):
        self.requests.append((url, timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def discovery_work(key, title, *, abstract="Adaptive retrieval uses fixed evaluation data.", year=2025, **fields):
    index = {}
    for offset, word in enumerate(abstract.split()):
        index.setdefault(word, []).append(offset)
    return dict(id=f"https://openalex.org/{key}", title=title, publication_year=year,
                abstract_inverted_index=index, **fields)


def discovery_arxiv(arxiv_id, title, abstract="Adaptive retrieval uses fixed evaluation data."):
    from tests.paper_add_fakes import paper

    return dict(paper(arxiv_id, title), abstract=abstract)


def insert_discovery_paper(conn, key, title, abstract, **meta):
    import json

    conn.execute("INSERT INTO papers(id,title,abstract,year,url,meta_json) VALUES (?,?,?,?,?,?)",
                 (key, title, abstract, 2025, f"https://example.org/papers/{key}", json.dumps(meta)))
    conn.commit()
