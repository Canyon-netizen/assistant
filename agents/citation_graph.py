"""agents.citation_graph — 引用图谱（C-022）。

路径选择：与 scorer / number_checker / calibration 同放在 agents/ 下。

核心能力：
- CitationNode：claim / source / entity 三种节点
- CitationEdge：cites / supports / contradicts / derived_from 四种关系
- CitationGraph：
  - add_claim / add_source / add_entity — 节点增删
  - link — 加边；同向同关系去重
  - get_provenance — 反向溯源（防循环）
  - get_confidence — 可信度传播（递归 + 防循环）
  - stats — 出入度统计
  - components — 连通分量
  - to_dict / from_dict — 序列化

修复 spec bug：
1. get_confidence 在循环引用下无限递归 → 加 visited
2. link 重复边累积 → 加 dedup（同 source→target + relation 才视为重复）
3. _traverse_back 已用 visited 防循环（spec 已正确）
"""
from __future__ import annotations

import hashlib
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class CitationNode:
    """引用图节点。"""
    node_id: str
    node_type: str           # "claim" | "source" | "entity"
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    score: float = 0.0      # 0.0 ~ 1.0，可信度得分
    children: List[str] = field(default_factory=list)  # 出边指向的节点

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "content": self.content,
            "metadata": dict(self.metadata),
            "score": self.score,
            "children": list(self.children),
        }


@dataclass
class CitationEdge:
    """引用关系边。"""
    source_id: str
    target_id: str
    relation: str           # "cites" | "supports" | "contradicts" | "derived_from"
    confidence: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "target_id": self.target_id,
            "relation": self.relation,
            "confidence": self.confidence,
        }


# ─── 图 ──────────────────────────────────────────────────────────────────


# 默认权重：positive edges 提升置信度，negative 拉低
RELATION_WEIGHT: Dict[str, float] = {
    "cites": 1.0,
    "supports": 1.0,
    "derived_from": 1.0,
    "contradicts": -1.0,
}


class CitationGraph:
    """有向引用图。"""

    def __init__(self) -> None:
        self.nodes: Dict[str, CitationNode] = {}
        self.edges: List[CitationEdge] = []
        # 邻接表：outgoing (source -> [(target, relation)]) / incoming 反向
        self._out: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        self._in: Dict[str, List[Tuple[str, str]]] = defaultdict(list)

    # ── 节点 ──

    def _make_id(self, content: str, prefix: str) -> str:
        h = hashlib.md5(content.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
        return f"{prefix}:{h}"

    def add_claim(self, claim: str, metadata: Optional[Dict[str, Any]] = None,
                  score: float = 0.0) -> str:
        """添加声明节点；幂等（同内容返回同 id）。"""
        node_id = self._make_id(claim, "claim")
        if node_id in self.nodes:
            return node_id
        self.nodes[node_id] = CitationNode(
            node_id=node_id, node_type="claim", content=claim,
            metadata=metadata or {}, score=score,
        )
        return node_id

    def add_source(self, url: str, title: str = "", content: str = "",
                   reliability: float = 0.8) -> str:
        """添加来源节点；幂等（同 url 返回同 id）。"""
        node_id = self._make_id(url, "source")
        if node_id in self.nodes:
            return node_id
        self.nodes[node_id] = CitationNode(
            node_id=node_id, node_type="source",
            content=title or content or url,
            metadata={"url": url, "reliability": reliability},
            score=reliability,
        )
        return node_id

    def add_entity(self, name: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """添加实体节点（如"Transformer"、"RLHF"）。"""
        node_id = self._make_id(name, "entity")
        if node_id in self.nodes:
            return node_id
        self.nodes[node_id] = CitationNode(
            node_id=node_id, node_type="entity", content=name,
            metadata=metadata or {},
        )
        return node_id

    def add_node(self, node: CitationNode) -> str:
        """添加一个已构造的节点；幂等。"""
        if node.node_id in self.nodes:
            return node.node_id
        self.nodes[node.node_id] = node
        return node.node_id

    def remove_node(self, node_id: str) -> bool:
        """删除节点及所有相关边。"""
        if node_id not in self.nodes:
            return False
        del self.nodes[node_id]
        self.edges = [
            e for e in self.edges
            if e.source_id != node_id and e.target_id != node_id
        ]
        self._rebuild_index()
        return True

    # ── 边 ──

    def link(self, source_id: str, target_id: str,
             relation: str = "cites", confidence: float = 1.0) -> bool:
        """在两节点之间加引用边；同 source→target + relation 已存在时去重返回 False。

        Returns:
            True 表示新增，False 表示重复边。
        """
        if source_id not in self.nodes:
            raise ValueError(f"source node 不存在: {source_id}")
        if target_id not in self.nodes:
            raise ValueError(f"target node 不存在: {target_id}")
        confidence = max(0.0, min(1.0, float(confidence)))
        # dedup 检查
        for e in self.edges:
            if (e.source_id == source_id and e.target_id == target_id
                    and e.relation == relation):
                return False
        self.edges.append(CitationEdge(
            source_id=source_id, target_id=target_id,
            relation=relation, confidence=confidence,
        ))
        if target_id not in self.nodes[source_id].children:
            self.nodes[source_id].children.append(target_id)
        self._out[source_id].append((target_id, relation))
        self._in[target_id].append((source_id, relation))
        return True

    def _rebuild_index(self) -> None:
        """节点删除后重建邻接表。"""
        self._out = defaultdict(list)
        self._in = defaultdict(list)
        for e in self.edges:
            self._out[e.source_id].append((e.target_id, e.relation))
            self._in[e.target_id].append((e.source_id, e.relation))
        # children 也要同步
        for nid, node in self.nodes.items():
            node.children = [t for t, _ in self._out[nid]]

    # ── 查询 ──

    def get_provenance(self, node_id: str) -> List[CitationNode]:
        """反向溯源：从节点沿 incoming 边走到所有 source/上游节点。"""
        if node_id not in self.nodes:
            return []
        path: List[CitationNode] = []
        visited: Set[str] = set()
        self._traverse_back(node_id, path, visited)
        return path

    def _traverse_back(self, node_id: str, path: List[CitationNode],
                        visited: Set[str]) -> None:
        for src_id, _ in self._in.get(node_id, []):
            if src_id in visited:
                continue
            visited.add(src_id)
            node = self.nodes.get(src_id)
            if node is not None:
                path.append(node)
                self._traverse_back(src_id, path, visited)

    def get_confidence(self, node_id: str) -> float:
        """计算节点综合可信度（沿 incoming 边递归 + 防循环）。

        算法：
            - 节点自身 score > 0 → 用 score
            - 否则取 incoming 边的加权平均（relation 权重 × 置信度）
            - 遇到循环 visited → 视作中性 0.5
        """
        if node_id not in self.nodes:
            return 0.0
        node = self.nodes[node_id]
        if node.score > 0:
            return node.score
        incoming = self._in.get(node_id, [])
        if not incoming:
            return 0.5  # 无来源：中性

        visited: Set[str] = {node_id}
        return self._recursive_confidence(node_id, visited)

    def _recursive_confidence(self, node_id: str,
                               visited: Set[str]) -> float:
        node = self.nodes[node_id]
        if node.score > 0:
            return node.score

        incoming = self._in.get(node_id, [])
        if not incoming:
            return 0.5

        total = 0.0
        weight_sum = 0.0
        for src_id, relation in incoming:
            w = RELATION_WEIGHT.get(relation, 0.0)
            # 跳过 negative relation（矛盾关系不应该拉低源节点的可信度）
            if w <= 0:
                continue
            if src_id in visited:
                # 循环：跳过避免递归
                continue
            visited.add(src_id)
            sub = self._recursive_confidence(src_id, visited)
            visited.discard(src_id)
            edge = next((e for e in self.edges
                          if e.source_id == src_id
                          and self._in[node_id]
                          and any(s == src_id for s, _ in self._in[node_id])),
                         None)
            edge_conf = edge.confidence if edge else 1.0
            total += sub * edge_conf * w
            weight_sum += edge_conf * w

        if weight_sum == 0:
            return 0.5
        return total / weight_sum

    def stats(self) -> Dict[str, Any]:
        """出入度统计。"""
        in_deg = {nid: len(self._in.get(nid, [])) for nid in self.nodes}
        out_deg = {nid: len(self._out.get(nid, [])) for nid in self.nodes}
        # 按节点类型聚合
        type_count: Dict[str, int] = defaultdict(int)
        for n in self.nodes.values():
            type_count[n.node_type] += 1
        # relation 分布
        relation_count: Dict[str, int] = defaultdict(int)
        for e in self.edges:
            relation_count[e.relation] += 1
        return {
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "by_type": dict(type_count),
            "by_relation": dict(relation_count),
            "in_degree": in_deg,
            "out_degree": out_deg,
            "max_in_degree": max(in_deg.values()) if in_deg else 0,
            "max_out_degree": max(out_deg.values()) if out_deg else 0,
        }

    def components(self) -> List[List[str]]:
        """弱连通分量（无向化后 BFS）。"""
        if not self.nodes:
            return []
        adj: Dict[str, Set[str]] = defaultdict(set)
        for src, outs in self._out.items():
            for tgt, _ in outs:
                adj[src].add(tgt)
                adj[tgt].add(src)
        for nid in self.nodes:
            adj.setdefault(nid, set())

        seen: Set[str] = set()
        comps: List[List[str]] = []
        for nid in self.nodes:
            if nid in seen:
                continue
            stack = [nid]
            seen.add(nid)
            current: List[str] = []
            while stack:
                cur = stack.pop()
                current.append(cur)
                for nb in adj[cur]:
                    if nb not in seen:
                        seen.add(nb)
                        stack.append(nb)
            comps.append(current)
        return comps

    # ── 序列化 ──

    def to_dict(self) -> Dict[str, Any]:
        return {
            "nodes": {nid: n.to_dict() for nid, n in self.nodes.items()},
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CitationGraph":
        g = cls()
        for node_dict in (data.get("nodes") or {}).values():
            g.nodes[node_dict["node_id"]] = CitationNode(
                node_id=node_dict["node_id"],
                node_type=node_dict["node_type"],
                content=node_dict["content"],
                metadata=node_dict.get("metadata") or {},
                score=node_dict.get("score", 0.0),
                children=list(node_dict.get("children") or []),
            )
        for edge_dict in (data.get("edges") or []):
            g.link(
                edge_dict["source_id"], edge_dict["target_id"],
                relation=edge_dict.get("relation", "cites"),
                confidence=edge_dict.get("confidence", 1.0),
            )
        return g

    # ── 与 citation_network 兼容：从 paper dicts 构建 ──

    @classmethod
    def from_papers(cls, papers: List[Dict[str, Any]]) -> "CitationGraph":
        """从论文 dict 列表构建引用图（兼容 citation_network 的输出）。

        期望每篇 dict 含: id / title / year / citations (list of arxiv_id)
        """
        g = cls()
        for p in papers:
            paper_id = str(p.get("id") or p.get("arxiv_id") or "")
            if not paper_id:
                continue
            # 直接构造 source 节点承载论文
            g.add_node(CitationNode(
                node_id=paper_id,
                node_type="source",
                content=p.get("title", ""),
                metadata={"year": p.get("year"), "url": p.get("url") or ""},
                score=float(p.get("score", 0.0)),
            ))
        for p in papers:
            src = str(p.get("id") or p.get("arxiv_id") or "")
            for cited in (p.get("citations") or []):
                tgt = str(cited)
                if tgt in g.nodes:
                    try:
                        g.link(src, tgt, relation="cites")
                    except ValueError:
                        pass
        return g


@dataclass
class CitationMetadata:
    """指定官方记录中的书目信息，不含摘要或内容正确性评价。"""
    provider: str
    identifier: str
    title: str
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    record_url: str = ""
    response_sha256: str = ""

    def to_dict(self):
        from dataclasses import asdict
        data = asdict(self)
        data.update(authors_count=len(self.authors), authors_limited=len(self.authors) > 100 or any(len(a) > 200 for a in self.authors))
        data['authors'] = [a[:200] for a in self.authors[:100]]
        return data


class CitationIdentityVerifier:
    """无模型的官方记录查询。只从固定 HTTPS 来源读取有明确标识的记录。"""
    MAX_BYTES = 512 * 1024
    HOSTS = {"api.crossref.org", "api.datacite.org", "export.arxiv.org",
             "proceedings.mlr.press", "aclanthology.org", "openaccess.thecvf.com"}
    _rate_lock = threading.Lock()
    _last_request = {}

    def __init__(self, fetch=None, clock=None, sleep=None):
        import time
        self.fetch = fetch or self._http
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.cache = {}

    @staticmethod
    def _normal(value):
        import html, unicodedata
        return ' '.join(unicodedata.normalize('NFKC', html.unescape(str(value or ''))).split()).casefold()

    @staticmethod
    def doi(value):
        import re
        from urllib.parse import urlsplit, unquote
        if not isinstance(value, str) or len(value) > 2000:
            return None
        value = value.strip()
        if value.lower().startswith('doi:'):
            value = value[4:].strip()
        if '://' in value:
            try:
                parts = urlsplit(value)
                invalid = parts.hostname not in {'doi.org', 'dx.doi.org'} or parts.username or parts.password or parts.port
            except ValueError:
                return None
            if invalid:
                return None
            value = unquote(parts.path.lstrip('/'))
        return value.casefold() if re.fullmatch(r'10\.[0-9]{4,9}/[^\s<>]{1,512}', value) else None

    @staticmethod
    def arxiv(value):
        import re
        from urllib.parse import urlsplit, unquote
        if not isinstance(value, str) or len(value) > 2000:
            return None
        value = value.strip()
        if value.lower().startswith('arxiv:'):
            value = value[6:].strip()
        if '://' in value:
            try:
                parts = urlsplit(value)
                invalid = parts.hostname not in {'arxiv.org', 'www.arxiv.org', 'export.arxiv.org'} or parts.username or parts.password or parts.port
            except ValueError:
                return None
            if invalid:
                return None
            match = re.fullmatch(r'/(?:abs|pdf)/(.+?)(?:\.pdf)?/?', parts.path)
            if not match:
                return None
            value = unquote(match[1])
        pattern = r'(?:[0-9]{2}(?:0[1-9]|1[0-2])\.[0-9]{4,5}|[a-z][a-z.-]*/[0-9]{2}(?:0[1-9]|1[0-2])[0-9]{3})(?:v[1-9][0-9]*)?'
        return value if re.fullmatch(pattern, value) else None

    @classmethod
    def publisher_page(cls, value):
        import re
        from urllib.parse import urlsplit, urlunsplit
        if not isinstance(value, str) or len(value) > 2000:
            return None
        try:
            parts = urlsplit(value)
            invalid = parts.scheme not in {'http', 'https'} or parts.username or parts.password or parts.port
        except ValueError:
            return None
        if invalid:
            return None
        host, path = parts.hostname, parts.path
        if host == 'proceedings.mlr.press':
            match = re.fullmatch(r'/(v[0-9]+)/([A-Za-z0-9_-]+)(?:/\2)?\.(?:html|pdf)', path)
            if not match:
                return None
            path = f'/{match[1]}/{match[2]}.html'
        elif host == 'aclanthology.org':
            if not re.fullmatch(r'/[A-Za-z0-9][A-Za-z0-9.-]*(?:\.pdf)?/?', path):
                return None
            path = path.rstrip('/').removesuffix('.pdf') + '/'
        elif host == 'openaccess.thecvf.com':
            if not re.fullmatch(r'/content/[A-Za-z0-9_/-]+/(?:html|papers)/[A-Za-z0-9_()-]+\.(?:html|pdf)', path):
                return None
            path = path.replace('/papers/', '/html/').removesuffix('.pdf')
            if not path.endswith('.html'):
                path += '.html'
        else:
            return None
        return urlunsplit(('https', host, path, '', ''))

    @classmethod
    def _allowed(cls, url):
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            return (parts.scheme == 'https' and parts.hostname in cls.HOSTS and not parts.username
                    and not parts.password and parts.port in {None, 443})
        except ValueError:
            return False

    def _http(self, url, timeout, deadline):
        import time
        import urllib.request
        from urllib.parse import urlsplit
        origin = urlsplit(url).hostname
        verifier = self
        class OfficialRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not verifier._allowed(newurl) or urlsplit(newurl).hostname != origin:
                    raise ValueError('官方查询重定向越界')
                return super().redirect_request(req, fp, code, msg, headers, newurl)
        request = urllib.request.Request(url, headers={'User-Agent': 'ResearchAssistant/1.0 (citation-metadata)',
                                                       'Accept': 'application/json,application/atom+xml,text/html'})
        with urllib.request.build_opener(OfficialRedirect()).open(request, timeout=timeout) as response:
            data = bytearray()
            while len(data) <= self.MAX_BYTES:
                if time.monotonic() >= deadline:
                    raise TimeoutError('本轮预算耗尽')
                chunk = response.read1(min(64 * 1024, self.MAX_BYTES + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > self.MAX_BYTES:
                raise ValueError('官方响应超过长度上限')
            return {'body': bytes(data), 'url': response.geturl()}

    def _request(self, url, deadline):
        from urllib.parse import urlsplit
        import urllib.error
        if url in self.cache:
            result = self.cache[url]
            if isinstance(result, Exception):
                raise result
            return result
        if not self._allowed(url):
            raise ValueError('不支持的官方地址')
        try:
            host = urlsplit(url).hostname
            with self._rate_lock:
                now = self.clock()
                delay = self._last_request.get(host, -10000) + (3.0 if host == 'export.arxiv.org' else .5) - now
                if max(0, delay) >= deadline - now:
                    raise TimeoutError('本轮预算耗尽')
                if delay > 0:
                    self.sleep(delay)
                self._last_request[host] = self.clock()
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise TimeoutError('本轮预算耗尽')
            result = self.fetch(url, min(4.0, remaining), deadline)
            body, final_url = result['body'], result.get('url', url)
            if not isinstance(body, bytes) or len(body) > self.MAX_BYTES:
                raise ValueError('官方响应无法判读或超过长度上限')
            if not self._allowed(final_url) or urlsplit(final_url).hostname != host:
                raise ValueError('官方查询重定向越界')
            if self.clock() >= deadline:
                raise TimeoutError('本轮预算耗尽')
            result = dict(result, url=final_url)
            self.cache[url] = result
            return result
        except Exception as exc:
            self.cache[url] = exc
            raise

    @staticmethod
    def _year(value):
        import re
        match = re.match(r'([12][0-9]{3})(?:\D|$)', str(value or ''))
        return int(match[1]) if match else None

    def _doi_record(self, identifier, deadline):
        import json
        import urllib.error
        from urllib.parse import quote
        from hashlib import sha256
        tried = []
        for provider, base in [('Crossref', 'https://api.crossref.org/works/'), ('DataCite', 'https://api.datacite.org/dois/')]:
            url = base + quote(identifier, safe='')
            tried.append(provider)
            try:
                response = self._request(url, deadline)
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    continue
                raise
            data = json.loads(response['body'])
            if provider == 'Crossref':
                record = data.get('message')
                if data.get('status') != 'ok' or not isinstance(record, dict):
                    raise ValueError('Crossref 响应不是单条记录')
                found = self.doi(record.get('DOI'))
                titles = record.get('title')
                title = titles[0] if isinstance(titles, list) and titles else ''
                authors = [' '.join(str(a.get(k) or '') for k in ('given', 'family')).strip() for a in (record.get('author') or []) if isinstance(a, dict)]
                year = None
                for key in ('published', 'published-print', 'published-online', 'issued'):
                    dates = (record.get(key) or {}).get('date-parts') or []
                    if dates and isinstance(dates[0], list) and dates[0]:
                        year = self._year(dates[0][0]); break
            else:
                record = (data.get('data') or {}).get('attributes')
                if not isinstance(record, dict) or data['data'].get('type') != 'dois':
                    raise ValueError('DataCite 响应不是 DOI 记录')
                found = self.doi(record.get('doi'))
                if self.doi(data['data'].get('id')) != found:
                    raise ValueError('DataCite 标识字段冲突')
                titles = record.get('titles') or []
                title = titles[0].get('title') if titles and isinstance(titles[0], dict) else ''
                authors = [str(a.get('name') or '').strip() for a in record.get('creators', []) if isinstance(a, dict)]
                year = self._year(record.get('publicationYear'))
            if found != identifier:
                raise ValueError('官方返回的 DOI 与请求标识不符')
            if not isinstance(title, str) or not title.strip() or len(title) > 2000:
                raise ValueError('官方记录没有可读标题')
            return CitationMetadata(provider, identifier, title, [a for a in authors if a], year,
                                    response['url'], sha256(response['body']).hexdigest())
        return {'status': 'not_found', 'reason': 'Crossref 和 DataCite 公开记录均未收录；不能据此断言论文不存在', 'queried': tried}

    def _arxiv_record(self, identifier, deadline):
        import re
        from urllib.parse import urlencode
        from xml.etree import ElementTree as ET
        from hashlib import sha256
        url = 'https://export.arxiv.org/api/query?' + urlencode({'id_list': identifier, 'max_results': 1})
        response = self._request(url, deadline)
        body = response['body']
        if re.search(br'<!DOCTYPE|<!ENTITY', body, re.I):
            raise ValueError('不接受带实体声明的 XML')
        root = ET.fromstring(body)
        atom = '{http://www.w3.org/2005/Atom}'
        if root.tag != atom + 'feed':
            raise ValueError('arXiv 响应不是 Atom feed')
        entries = root.findall(atom + 'entry')
        if not entries:
            return {'status': 'not_found', 'reason': 'arXiv 指定标识查询没有返回记录；不代表其他来源不存在', 'queried': ['arXiv']}
        if len(entries) != 1:
            raise ValueError('arXiv 返回多个记录，无法唯一定位')
        entry = entries[0]
        found = self.arxiv(entry.findtext(atom + 'id', ''))
        # 无版本标识允许返回最新版本；显式 vN 则必须就是该版本。
        if not found or (found != identifier if re.search(r'v[0-9]+$', identifier) else re.sub(r'v[0-9]+$', '', found) != identifier):
            raise ValueError('arXiv 返回标识或版本与请求不符')
        title = entry.findtext(atom + 'title', '').strip()
        if not title or len(title) > 2000:
            raise ValueError('arXiv 记录缺少标题')
        authors = [a.findtext(atom + 'name', '').strip() for a in entry.findall(atom + 'author')]
        return CitationMetadata('arXiv', found, ' '.join(title.split()), [a for a in authors if a],
                                self._year(entry.findtext(atom + 'published')), response['url'], sha256(body).hexdigest())

    def _page_record(self, url, deadline):
        from html.parser import HTMLParser
        from hashlib import sha256
        from urllib.parse import urlsplit
        class Tags(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True); self.values = {}
            def handle_starttag(self, tag, attrs):
                if tag.lower() != 'meta':
                    return
                attrs = dict(attrs)
                key, content = attrs.get('name', '').lower(), attrs.get('content', '')
                if key.startswith('citation_') and content.strip():
                    self.values.setdefault(key, []).append(content.strip())
        response = self._request(url, deadline)
        if urlsplit(response['url']).path.rstrip('/') != urlsplit(url).path.rstrip('/'):
            raise ValueError('官方页面重定向到另一条记录')
        tags = Tags(); tags.feed(response['body'].decode('utf-8', errors='replace'))
        titles = tags.values.get('citation_title') or []
        if not titles or len(titles[0]) > 2000 or len({self._normal(t) for t in titles}) != 1:
            raise ValueError('官方页面缺少唯一 citation_title，未把网页标题当论文证据')
        date = (tags.values.get('citation_publication_date') or tags.values.get('citation_date') or [''])[0]
        return CitationMetadata(urlsplit(url).hostname, url, titles[0],
                                tags.values.get('citation_author', []), self._year(date),
                                response['url'], sha256(response['body']).hexdigest())

    def verify(self, source, deadline):
        """核查一条来源；只归一化已声明的标识，不做标题搜索或自动补标识。"""
        import urllib.error
        from urllib.parse import urlsplit
        if not isinstance(source, dict):
            return {'status': 'unknown', 'reason': '保存来源格式无效，未联网', 'checks': []}
        expected = source.get('bibliography') if isinstance(source.get('bibliography'), dict) else {}
        dois, arxivs, pages = set(), set(), set()
        bad = False
        for key, parser, found in [('doi', self.doi, dois), ('arxiv_id', self.arxiv, arxivs)]:
            for obj in (source, expected):
                if obj.get(key):
                    value = parser(obj[key]); bad |= value is None
                    if value: found.add(value)
        pid = self.arxiv(source.get('paper_id'))
        if pid: arxivs.add(pid)
        for value in (source.get('url'), expected.get('url')):
            if not value: continue
            doi, arxiv, page = self.doi(value), self.arxiv(value), self.publisher_page(value)
            if doi: dois.add(doi)
            if arxiv: arxivs.add(arxiv)
            if page: pages.add(page)
        # 库的无版本 id 与同篇显式版本网址兼容；两个显式版本仍判冲突。
        import re
        versioned_bases = {re.sub(r'v[0-9]+$', '', value) for value in arxivs if re.search(r'v[0-9]+$', value)}
        arxivs -= versioned_bases
        if bad or any(len(group) > 1 for group in (dois, arxivs, pages)):
            return {'status': 'unknown', 'reason': '保存来源的标识无效或相互冲突，未联网', 'checks': []}
        requests = [('doi', value) for value in dois] + [('arxiv', value) for value in arxivs] + [('page', value) for value in pages]
        if not requests:
            return {'status': 'unknown', 'reason': '没有 DOI/arXiv 标识或受支持的官方论文页面，未联网', 'checks': []}
        title = source.get('title_en') or expected.get('title') or source.get('title') or ''
        if not isinstance(title, str) or len(title) > 2000 or (not source.get('title_en') and expected.get('title_limited')):
            return {'status': 'unknown', 'reason': '保存题名缺失、格式错误或被截断，未联网', 'checks': []}
        checks = []
        for kind, identifier in requests:
            check = {'kind': kind, 'identifier': identifier, 'status': 'unknown'}
            try:
                record = {'doi': self._doi_record, 'arxiv': self._arxiv_record, 'page': self._page_record}[kind](identifier, deadline)
                if isinstance(record, dict):
                    check.update(record)
                else:
                    check['record'] = record.to_dict()
                    check['title_comparison'] = {'expected': title, 'reported': record.title}
                    check['status'] = 'matched' if title and self._normal(title) == self._normal(record.title) else 'title_differs' if title else 'record_only'
                    check['reason'] = {'matched': '官方记录存在，保存题名与其一致', 'title_differs': '官方记录存在，但保存题名与其不同，需人工复核', 'record_only': '官方记录存在，保存来源缺少题名，未完成对应比较'}[check['status']]
                    check['year_comparison'] = {'expected': expected.get('year'), 'reported': record.year,
                        'status': 'not_checked' if not expected.get('year') or not record.year else 'same' if str(expected['year']) == str(record.year) else 'differs'}
                    authors = expected.get('authors')
                    check['authors_comparison'] = {'status': 'not_checked' if not isinstance(authors, list) or not authors or not record.authors else 'partial' if expected.get('authors_limited') or check['record']['authors_limited'] else
                        'same' if sorted(self._normal(a) for a in authors) == sorted(self._normal(a) for a in record.authors) else 'differs',
                        'expected': authors[:100] if isinstance(authors, list) else None, 'reported': check['record']['authors']}
            except urllib.error.HTTPError as exc:
                check['reason'] = f'官方来源 HTTP {exc.code}，核验未知'
                check['http_status'] = exc.code
                if exc.code == 404:
                    check.update(status='not_found', reason='指定官方页面未返回记录；不代表论文不存在')
            except Exception as exc:
                if isinstance(exc, (TimeoutError, urllib.error.URLError)):
                    check['reason'] = '官方请求超时或本轮预算耗尽' if isinstance(exc, TimeoutError) else '官方来源网络不可达，核验未知'
                elif type(exc) is ValueError:
                    check['reason'] = str(exc)
                else:
                    check['reason'] = f'官方响应无法判读（{type(exc).__name__}），核验未知'
            checks.append(check)
        metadata_differs = any(c.get(key, {}).get('status') == 'differs' for c in checks for key in ('authors_comparison', 'year_comparison'))
        status = 'needs_review' if metadata_differs or any(c['status'] in {'title_differs', 'record_only'} for c in checks) else 'matched' if all(c['status'] == 'matched' for c in checks) else 'unknown'
        return {'status': status, 'reason': '只比较标识和题名；作者/年份的比较范围见各项，不认证研究内容或质量', 'checks': checks}
