"""科研博客的订阅解析、正文抓取与论文库入库。"""
from __future__ import annotations

import gzip
import http.client
import io
import ipaddress
import json
import logging
import re
import socket
import sqlite3
import ssl
import tempfile
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha1
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit

import db
from core.pull_state import current_db_path

DEFAULT_BLOG_SOURCES = [
    dict(id="hazy-research", name="Hazy Research (Stanford)",
         url="https://hazyresearch.stanford.edu/blog", kind="html",
         category="ai_research", link_pattern=r"/blog/20\d{2}-", enabled=True),
    dict(id="bair-blog", name="BAIR Blog (UC Berkeley)",
         url="https://bair.berkeley.edu/blog/feed.xml", kind="rss",
         category="ai_research", enabled=True),
    dict(id="lillog", name="Lil'Log (Lilian Weng)",
         url="https://lilianweng.github.io/index.xml", kind="rss",
         category="ai_research", enabled=True),
    dict(id="anthropic-research", name="Anthropic Research",
         url="https://www.anthropic.com/research", kind="html", category="ai_research",
         link_pattern="/research/", exclude_pattern="/research/team/", enabled=True),
    dict(id="huggingface-blog", name="Hugging Face Blog",
         url="https://huggingface.co/blog/feed.xml", kind="rss",
         category="ai_research", enabled=True),
    dict(id="thinking-machines", name="Thinking Machines Lab",
         url="https://thinkingmachines.ai/blog/", kind="html", category="ai_research",
         link_pattern="/blog/", enabled=True),
    dict(id="world-labs", name="World Labs", url="https://www.worldlabs.ai/blog",
         kind="html", category="world_model_3d", link_pattern="/blog/", enabled=True),
    dict(id="nvidia-tech-blog", name="NVIDIA Technical Blog",
         url="https://developer.nvidia.com/blog/feed/", kind="rss",
         category="world_model_3d", enabled=True),
    dict(id="deepmind-blog", name="Google DeepMind Blog",
         url="https://deepmind.google/blog/rss.xml", kind="rss",
         category="world_model_3d", enabled=True),
]

_LOG = logging.getLogger(__name__)
_SCHEMA_LOCK = Lock()
_MAX_BYTES = 5 * 1024 * 1024
_HEADERS = {"User-Agent": "ResearchAssistant/1.0 (+local)", "Accept-Encoding": "gzip"}
_FEED_TYPES = {"application/rss+xml", "application/atom+xml", "application/rdf+xml"}
_TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "_ga", "igshid"}
_NON_ARTICLE = re.compile(r"/(?:tags?|categor(?:y|ies)|authors?|about|people|team|page)(?:/|$)", re.I)
_ISO_DATE = re.compile(r"(?<!\d)20\d{2}-[01]\d-[0-3]\d(?!\d)")
_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_TEXT_DATE = re.compile(rf"\b(?:{_MONTH}\s+\d{{1,2}},?\s+20\d{{2}}|\d{{1,2}}\s+{_MONTH}\s+20\d{{2}})\b", re.I)
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_HIDDEN = set("head script style nav header footer aside noscript template svg".split())
_HEADINGS = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### "}
_BLOCK = set("address article blockquote div dl dt dd figure figcaption h1 h2 h3 h4 h5 h6 li main ol p pre section table tr ul".split())


_TUN_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def _require_public_ip(host: str, *, allow_tun_fake_ip: bool = False) -> None:
    ip = ipaddress.ip_address(host)
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if allow_tun_fake_ip and ip.version == 4 and ip in _TUN_FAKE_IP_NET:
        return
    if (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast):
        raise ValueError("博客 URL 不允许访问非公网地址")


def validate_public_url(url: str) -> str:
    """检查 URL 格式和字面地址。实际连接时也验证 DNS 和每次重定向。"""
    if (not isinstance(url, str) or len(url) > 2048 or
            re.search(r"[\x00-\x20\x7f-\x9f\\]", url)):
        raise ValueError("博客 URL 格式无效")
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    if (parts.scheme not in {"http", "https"} or not host or
            parts.username is not None or parts.port == 0 or "%" in host):
        raise ValueError("博客 URL 必须是有效的 HTTP 或 HTTPS 公网地址")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("博客 URL 不允许访问非公网地址")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        # 系统解析器也接受缩写、八进制和十六进制 IPv4。
        try:
            packed = socket.inet_aton(host)
        except OSError:
            if not re.fullmatch(r"[a-z0-9.-]+", host) or "." not in host:
                raise ValueError("博客 URL 缺少有效的公网域名") from None
        else:
            _require_public_ip(socket.inet_ntoa(packed))
    else:
        _require_public_ip(host)
    return url


def canonical_blog_url(url: str) -> str:
    parts = urlsplit(validate_public_url(url))
    host = parts.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    netloc = f"[{host}]" if ":" in host else host
    if parts.port and parts.port != (443 if parts.scheme == "https" else 80):
        netloc += f":{parts.port}"
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in _TRACKING]
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    return validate_public_url(parts._replace(netloc=netloc, path=path,
                                              query=urlencode(query), fragment="").geturl())


def _connect_public(host: str, port: int, deadline: float) -> socket.socket:
    try:
        ipaddress.ip_address(host)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, address in addresses:
        _require_public_ip(address[0], allow_tun_fake_ip=not is_literal_ip)
    last_error = OSError("没有可用的公网地址")
    for family, socktype, proto, _, address in addresses:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    raise last_error


def _remaining(deadline: float) -> float:
    timeout = deadline - monotonic()
    if timeout <= 0:
        raise TimeoutError("博客抓取超时")
    return timeout


def _http_get(url: str, timeout: int) -> tuple[bytes, dict, str]:
    deadline = monotonic() + timeout
    for _ in range(6):
        parts = urlsplit(canonical_blog_url(url))
        secure = parts.scheme == "https"
        cls = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        port = parts.port or (443 if secure else 80)
        if secure:
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            options = {'context': ctx}
        else:
            options = {}
        with closing(cls(parts.hostname, port, timeout=_remaining(deadline), **options)) as conn:
            # 固定连接到已校验的 DNS 结果，同时保留 Host、TLS SNI 和证书验证。
            sock = conn.sock = _connect_public(parts.hostname, port, deadline)
            try:
                if secure:
                    sock = conn.sock = options['context'].wrap_socket(sock, server_hostname=parts.hostname)
                sock.settimeout(_remaining(deadline))
                target = parts.path + ("?" + parts.query if parts.query else "")
                conn.request("GET", target, headers=_HEADERS)
                with conn.getresponse() as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.getheader("Location")
                        if not location:
                            raise OSError("博客重定向缺少目标 URL")
                        url = urljoin(url, location)
                        continue
                    if response.status != 200:
                        raise OSError(f"博客服务器返回 HTTP {response.status}")
                    body = bytearray()
                    while len(body) <= _MAX_BYTES and not response.isclosed():
                        sock.settimeout(_remaining(deadline))
                        part = response.read1(min(65536, _MAX_BYTES + 1 - len(body)))
                        if not part:
                            break
                        body.extend(part)
                    return bytes(body), dict(response.getheaders()), parts.geturl()
            finally:
                # 服务器用 Connection: close 时 HTTPConnection 会交出 socket。
                if conn.sock is None:
                    sock.close()
    raise OSError("博客重定向次数过多")


def _read_url(url: str, timeout: int, http_get) -> tuple[bytes, dict, str]:
    """注入的 http_get(url, timeout) 可返回 bytes 或 (bytes, headers)。"""
    url = canonical_blog_url(url)
    if http_get is None:
        raw, headers, effective_url = _http_get(url, timeout)
    else:
        result = http_get(url, timeout)
        raw, headers = result if isinstance(result, tuple) else (result, {})
        effective_url = url
    headers = {k.lower(): v for k, v in headers.items()}
    if len(raw) > _MAX_BYTES:
        raise ValueError("博客响应体超过 5 MiB")
    if "gzip" in headers.get("content-encoding", "").lower() or raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("博客响应体解压后超过 5 MiB")
    return raw.removeprefix(b"\xef\xbb\xbf"), headers, effective_url


def _clean(value: str) -> str:
    return " ".join(value.split())


def _date(value: str) -> str:
    value = _clean(value)
    match = _ISO_DATE.search(value)
    if match:
        try:
            return date.fromisoformat(match[0]).isoformat()
        except ValueError:
            pass
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (ValueError, TypeError, OverflowError):
        match = _TEXT_DATE.search(value)
        if match:
            candidate = re.sub(r"\bSept\b", "Sep", match[0].replace(",", ""), flags=re.I)
            for pattern in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
                try:
                    return datetime.strptime(candidate, pattern).date().isoformat()
                except ValueError:
                    continue
    return ""


class _ArticleParser(HTMLParser):
    """收集可见文本与元数据，保留正文段落和标题。"""

    def __init__(self, html: str):
        super().__init__()
        self.stack = []
        self.parts = {tag: [] for tag in ("body", "main", "article", "h1", "title", "author")}
        self.meta = {}
        self.times = []
        self.feed(html)
        self.close()

    def _append(self, value):
        tags = {tag for tag, _ in self.stack}
        hidden = _HIDDEN & tags
        if "title" in tags:
            self.parts["title"].append(value)
        if not hidden - {"header"}:
            if "h1" in tags:
                self.parts["h1"].append(value)
            if any(author for _, author in self.stack):
                self.parts["author"].append(value)
        if not hidden:
            self.parts["body"].append(value)
            for tag in tags & {"main", "article"}:
                self.parts[tag].append(value)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            for key in (attrs.get("property"), attrs.get("name"), attrs.get("itemprop")):
                if key and attrs.get("content"):
                    self.meta.setdefault(key.lower(), []).append(attrs["content"])
        if tag == "time" and attrs.get("datetime"):
            if not (_HIDDEN - {"header"}).intersection(t for t, _ in self.stack):
                self.times.append((any(t in {"main", "article"} for t, _ in self.stack),
                                   attrs["datetime"]))
        if tag == "br":
            self._append("\n")
        if tag not in _VOID:
            if len(self.stack) >= 256:
                raise ValueError("博客 HTML 嵌套层数过多")
            author = ("author" in (attrs.get("rel") or "").lower().split()
                      or attrs.get("itemprop") == "author")
            self.stack.append((tag, author))
            if author:
                self.parts["author"].append("\n")
            if tag in _BLOCK:
                self._append("\n\n" + _HEADINGS.get(tag, "- " if tag == "li" else ""))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                if tag in _BLOCK:
                    self._append("\n\n")
                del self.stack[i:]
                return

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        self._append(data.replace("\r\n", "\n").replace("\r", "\n")
                     if any(tag == "pre" for tag, _ in self.stack)
                     else re.sub(r"\s+", " ", data))

    def joined(self, tag):
        return "".join(self.parts[tag])

    def first_meta(self, *keys):
        return next((_clean(v) for key in keys for v in self.meta.get(key, []) if _clean(v)), "")


def _plain_html(html: str) -> str:
    return _clean(_ArticleParser(html).joined("body"))


def extract_blog_article(html_text: str, url: str) -> dict:
    parser = _ArticleParser(html_text)
    body = next((parser.joined(tag) for tag in ("article", "main", "body")
                 if parser.joined(tag).strip("# \n\t-")), "")
    body = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", body)
    body = re.sub(r"\n(?:[ \t]*\n)+", "\n\n", body).strip()
    heading = next((_clean(line).lstrip("# ") for line in parser.joined("h1").splitlines()
                    if line.strip("# ")), "")
    title = (parser.first_meta("og:title") or heading
             or _clean(parser.joined("title")) or _slug_title(url))
    authors = [_clean(v) for key in ("author", "article:author", "citation_author", "dc.creator")
               for v in parser.meta.get(key, []) if _clean(v)]
    authors.extend(_clean(v) for v in parser.joined("author").splitlines() if _clean(v))
    authors = list(dict.fromkeys(v for v in authors if not v.lower().startswith(("http:", "https:"))))
    published = (_date(parser.first_meta("article:published_time", "datepublished",
                                         "citation_publication_date", "date"))
                 or next((day for _, v in sorted(parser.times, key=lambda t: not t[0])
                          if (day := _date(v))), "") or _date(url))
    first_paragraph = next((part for part in body.split("\n\n") if not part.startswith(("#", "- "))), "")
    return dict(title=title, authors=authors, published=published,
                summary=(parser.first_meta("description", "og:description")
                         or _clean(first_paragraph))[:400], body_text=body)


def _link(href: str, base_url: str) -> str:
    if not href or href.startswith("#"):
        return ""
    try:
        return canonical_blog_url(urljoin(base_url, href.strip()))
    except ValueError:
        return ""


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1].lower()


def parse_feed_entries(raw: bytes, base_url: str, limit: int = 15) -> list[dict]:
    if limit <= 0:
        return []
    xml = raw.decode("utf-8-sig")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
        raise ValueError("博客订阅源包含不支持的 XML 声明")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("无法解析博客订阅源") from exc
    if _tag(root) not in {"rss", "feed", "rdf"}:
        raise ValueError("该响应不是 RSS 或 Atom 订阅源")
    xml_base = "{http://www.w3.org/XML/1998/namespace}base"
    out, seen = [], set()
    for container in (root, *(n for n in root if _tag(n) == "channel")):
        container_url = urljoin(base_url, root.get(xml_base, ""))
        if container is not root:
            container_url = urljoin(container_url, container.get(xml_base, ""))
        for node in container:
            if _tag(node) not in {"item", "entry"}:
                continue
            item_base = urljoin(container_url, node.get(xml_base, ""))
            fields = {}
            links, authors = [], []
            for child in node:
                name = _tag(child)
                value = "".join(child.itertext()).strip()
                if name == "link" and child.get("rel", "alternate") == "alternate":
                    links.append(_link(child.get("href") or value,
                                       urljoin(item_base, child.get(xml_base, ""))))
                elif name in {"author", "creator"}:
                    author_name = next(("".join(n.itertext()) for n in child if _tag(n) == "name"), value)
                    if _clean(author_name):
                        authors.append(_clean(author_name))
                elif value:
                    fields.setdefault(name, value)
            url = next((link for link in links if link), "")
            if not url or url in seen:
                continue
            seen.add(url)
            out.append(dict(url=url, title=_plain_html(fields.get("title", "")) or _slug_title(url),
                            published=next((day for key in ("pubdate", "published", "date", "updated")
                                            if (day := _date(fields.get(key, "")))), ""),
                            summary=_plain_html(fields.get("summary") or fields.get("description")
                                                or fields.get("content") or fields.get("encoded", ""))[:400],
                            authors=list(dict.fromkeys(authors))))
            if len(out) == limit:
                return out
    return out


class _IndexParser(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.anchors, self.feeds = [], []
        self.anchor = None
        self.tokens = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"article", "li"}:
            self.tokens.append(None)
        if tag == "a" and attrs.get("href"):
            self.anchor = dict(href=attrs["href"], start=len(self.tokens),
                               end=len(self.tokens), text=[], title=[],
                               label=attrs.get("aria-label") or attrs.get("title") or "")
            self.anchors.append(self.anchor)
        elif tag == "link" and attrs.get("href"):
            if ("alternate" in (attrs.get("rel") or "").lower().split() and
                    (attrs.get("type") or "").lower().split(";")[0].strip() in _FEED_TYPES):
                self.feeds.append(attrs["href"])
        elif tag == "time" and attrs.get("datetime"):
            self.tokens.append(attrs["datetime"])
        if self.anchor and tag in _HEADINGS:
            self.anchor["heading"] = tag

    def handle_endtag(self, tag):
        if tag in {"article", "li"}:
            self.tokens.append(None)
        if self.anchor and self.anchor.get("heading") == tag:
            self.anchor.pop("heading")
        if tag == "a" and self.anchor:
            self.anchor["end"] = len(self.tokens)
            self.anchor = None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if data.strip():
            self.tokens.append(data)
        if self.anchor:
            self.anchor["text"].append(data)
            if "heading" in self.anchor:
                self.anchor["title"].append(data)


def _nearby_date(tokens, start, end, previous_end, next_start):
    inside = " ".join(token for token in tokens[start:end] if token is not None)
    after = " ".join(token or "\x00" for token in tokens[end:min(next_start, end + 3)])
    before = " ".join(token or "\x00" for token in tokens[max(previous_end, start - 3):start])
    return (_date(inside) or _date(after.split("\x00", 1)[0][:200])
            or _date(before.rsplit("\x00", 1)[-1][-200:]))


def _slug_title(url: str) -> str:
    name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    name = re.sub(r"^(?:20\d\d-\d\d-\d\d)[_-]*", "", name)
    name = re.sub(r"\.(?:html?|php|aspx?)$", "", name, flags=re.I)
    return _clean(re.sub(r"[-_]+", " ", name)).title() or urlsplit(url).hostname


def _same_site(a: str, b: str) -> bool:
    # 主站与其子域可互链，常见的 www 前缀视为同一主站。
    a, b = a.removeprefix("www."), b.removeprefix("www.")
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def parse_html_index_entries(html_text: str, base_url: str, *, link_pattern: str = "",
                             exclude_pattern: str = "", limit: int = 15) -> list[dict]:
    if limit <= 0:
        return []
    include = re.compile(link_pattern) if link_pattern else None
    exclude = re.compile(exclude_pattern) if exclude_pattern else None
    base = urlsplit(canonical_blog_url(base_url))
    parser = _IndexParser(html_text)
    out = {}
    for i, anchor in enumerate(parser.anchors):
        url = _link(anchor["href"], base_url)
        if not url:
            continue
        target = urlsplit(url)
        path = unquote(target.path)
        is_home = path.rstrip("/") in {"", unquote(base.path).rstrip("/")}
        if (not _same_site(base.hostname, target.hostname) or _NON_ARTICLE.search(path)
                or (is_home and target.query in {"", base.query})
                or (include and not include.search(path)) or (exclude and exclude.search(path))):
            continue
        title = _clean("".join(anchor["title"] or anchor["text"])) or _clean(anchor["label"])
        if len(title) < 5 or title.lower() in {"read more", "learn more", "阅读全文", "阅读更多"}:
            title = _slug_title(url)
        start, end = anchor["start"], anchor["end"]
        next_start = parser.anchors[i + 1]["start"] if i + 1 < len(parser.anchors) else len(parser.tokens)
        previous_end = parser.anchors[i - 1]["end"] if i else 0
        published = _date(path) or _nearby_date(parser.tokens, start, end, previous_end, next_start)
        key = (target.netloc, target.path.rstrip("/"), target.query)
        if key not in out:
            out[key] = dict(url=url, title=title, published=published, summary="", authors=[])
        elif not out[key]["published"] and published:
            out[key]["published"] = published
    return sorted(out.values(), key=lambda post: post["published"], reverse=True)[:limit]


def fetch_blog_entries(source: dict, *, limit: int = 15, timeout: int = 15,
                       http_get=None) -> list[dict]:
    kind = source.get("kind", "auto")
    raw, headers, base = _read_url(source["url"], timeout, http_get)
    content_type = headers.get("content-type", "").split(";")[0].strip().lower()
    prefix = raw[:512]
    xml_header = content_type in _FEED_TYPES | {"text/xml", "application/xml"}
    xml_prefix = re.search(rb"<(?:rss\b|feed\b|\?xml\b)", prefix, re.I)
    if kind in {"auto", "rss"} and (xml_header or xml_prefix):
        if not re.search(rb"<html\b", prefix, re.I):
            return parse_feed_entries(raw, base, limit)
    html = raw.decode("utf-8", errors="replace")
    if kind == "auto":
        feeds = _IndexParser(html).feeds
        feed = next((url for href in feeds if (url := _link(href, base)) and url != base), "")
        if feed:
            try:
                feed_raw, _, feed_url = _read_url(feed, timeout, http_get)
                return parse_feed_entries(feed_raw, feed_url, limit)
            except (OSError, http.client.HTTPException, ValueError, EOFError) as exc:
                _LOG.debug("博客自动发现订阅源失败，改读列表页：%s", exc)
    return parse_html_index_entries(html, base, link_pattern=source.get("link_pattern", ""),
                                    exclude_pattern=source.get("exclude_pattern", ""), limit=limit)


def _metadata(row) -> dict:
    try:
        meta = json.loads(row["meta_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _existing_article(conn, url):
    return conn.execute("SELECT * FROM papers WHERE url=? ORDER BY source='blog' DESC, id LIMIT 1",
                        (url,)).fetchone()


def _vector_status(total: int, stored: int, requested: bool) -> str:
    if total and stored == total:
        return "ok"
    if stored:
        return "partial"
    return "unavailable" if total and requested else "skipped"


def _duplicate(conn, row, url, embed):
    if row is None:
        return None
    meta = _metadata(row)
    local_txt = meta.get("local_txt")
    if meta.get("chunk_basis") != "fulltext" and not (
        isinstance(local_txt, str) and local_txt and Path(local_txt).is_file()
    ):
        return None
    from core.sections import is_reference_section

    counts = conn.execute(
        "SELECT c.section, COUNT(*), COUNT(e.chunk_id) FROM chunks c "
        "LEFT JOIN embeddings e ON e.chunk_id=c.id WHERE c.paper_id=? GROUP BY c.section",
        (row["id"],)).fetchall()
    total = sum(n for _, n, _ in counts)
    if not total:
        return None
    eligible = sum(n for section, n, _ in counts if not is_reference_section(section))
    stored = sum(n for section, _, n in counts if not is_reference_section(section))
    return dict(status="ok", result="duplicate", paper_id=row["id"], title=row["title"],
                url=url, venue=row["venue"], published=meta.get("published") or "",
                total_chunks=total, embedded_chunks=stored,
                embed_status=_vector_status(eligible, stored, embed),
                local_txt=meta.get("local_txt") or "")


def _blog_chunks(text: str):
    from core.sections import MARKDOWN_HEADING_RE
    from indexer.chunker import SECTION_MAX_CHARS, SECTION_OVERLAP, chunk_text

    # HTML 已提供明确的标题边界。每节单独切块，长参考文献也沿用段名。
    headings = list(MARKDOWN_HEADING_RE.finditer(text))
    start, section = 0, ""
    chunks = []
    for heading in [*headings, None]:
        end = heading.start() if heading else len(text)
        for _, _, piece in chunk_text(text[start:end], SECTION_MAX_CHARS, SECTION_OVERLAP):
            chunks.append((section, piece))
        if heading:
            start, section = end, heading[1].strip()
    return chunks


def _insert_article(conn, pid, url, venue, source_name, article, txt_path, pieces):
    from core.sections import is_reference_section
    from db.arxiv_source import _write_authors
    from db.fts_shape import fts_delete_paper, fts_insert_chunk
    from db.indexer.paper_schema import upsert_paper_meta_fts

    published = article["published"]
    year = int(published[:4]) if published else date.today().year
    meta = dict(chunk_basis="fulltext", local_txt=str(txt_path), blog_source=source_name,
                published=published, authors=article["authors"])
    conn.execute(
        "INSERT INTO papers (id,title,abstract,year,venue,url,source,meta_json) "
        "VALUES (?,?,?,?,?,?,'blog',?) ON CONFLICT(id) DO UPDATE SET "
        "title=excluded.title, abstract=excluded.abstract, year=excluded.year, "
        "venue=excluded.venue, url=excluded.url, source=excluded.source, meta_json=excluded.meta_json",
        (pid, article["title"], article["summary"], year, venue, url,
         json.dumps(meta, ensure_ascii=False)))
    _write_authors(conn, pid, article["authors"])
    upsert_paper_meta_fts(conn, pid, article["title"], article["summary"])
    if conn.execute("SELECT 1 FROM chunks WHERE paper_id=? LIMIT 1", (pid,)).fetchone():
        fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
    eligible = []
    for seq, (section, piece) in enumerate(pieces):
        cid = conn.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (pid, seq, piece, section, len(piece) // 4)).lastrowid
        fts_insert_chunk(conn, cid, piece, pid)
        if not is_reference_section(section):
            eligible.append((cid, piece))
    return eligible


def _atomic_text(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def _store_article(conn, pid, url, venue, source_name, article, txt_path, pieces):
    eligible = _insert_article(conn, pid, url, venue, source_name, article, txt_path, pieces)
    txt_path.parent.mkdir(parents=True, exist_ok=True)
    previous = txt_path.read_bytes() if txt_path.exists() else None
    _atomic_text(txt_path, article["body_text"].encode("utf-8"))
    try:
        conn.commit()
    except sqlite3.Error:
        if previous is None:
            txt_path.unlink(missing_ok=True)
        else:
            _atomic_text(txt_path, previous)
        raise
    return eligible


def _embed_chunks(conn, chunks) -> int:
    import math
    import struct

    from app.backend.config import config
    from core import embed_limits
    from indexer.pipeline import EMBED_MODEL, _vec_blob
    from indexer.search import resolve_embed_url

    model = str(config.llm.embed_model or "").strip() or EMBED_MODEL
    rows, dim = [], None
    try:
        base = resolve_embed_url()
        embed_limits.guard_backend(base)
        backend = embed_limits.detect_backend(base, timeout=embed_limits.detect_timeout())
        if not backend.endpoint:
            raise RuntimeError(backend.error)
        for cid, piece in chunks:
            vec, _, error = embed_limits.embed_one(
                base + backend.endpoint, model, piece, timeout=embed_limits.embed_timeout(),
                oai=backend.oai, base=base)
            if not vec or (dim and len(vec) != dim) or not all(math.isfinite(v) for v in vec):
                _LOG.debug("博客正文块 %s 无可用向量：%s", cid, error)
                continue
            rows.append((len(vec), _vec_blob(vec, dtype="fp16"), model, cid))
            dim = len(vec)
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError, struct.error) as exc:
        _LOG.info("博客向量化降级：%s", exc)
    if not rows:
        return 0
    try:
        with conn:
            return conn.executemany(
                "INSERT OR IGNORE INTO embeddings (chunk_id,dim,vector,model) "
                "SELECT id,?,?,? FROM chunks WHERE id=?", rows).rowcount
    except sqlite3.Error as exc:
        _LOG.warning("博客向量保存失败，正文已提交：%s", exc)
        return 0


def ingest_blog_article(url, *, source_name="", db_path=None, data_dir=None,
                        embed=True, http_get=None) -> dict:
    """入库正文与 FTS，提交后再尝试向量化。data_dir 可指定默认库的数据根。"""

    canonical_url = canonical_blog_url(url)
    host = urlsplit(canonical_url).hostname
    if db_path is None:
        db_path = Path(data_dir) / "papers.db" if data_dir is not None else current_db_path()
    path = Path(db_path).expanduser().resolve()
    # 首次设置 WAL 的 PRAGMA 可能绕过 busy_timeout，同进程避免并发建库。
    with _SCHEMA_LOCK:
        connection = db.connect(str(path))
    with closing(connection) as conn:
        conn.row_factory = sqlite3.Row
        duplicate = _duplicate(conn, _existing_article(conn, canonical_url), canonical_url, embed)
        if duplicate:
            return duplicate

        raw, _, effective_url = _read_url(canonical_url, 15, http_get)
        article = extract_blog_article(raw.decode("utf-8", errors="replace"), effective_url)
        if len(article["body_text"]) < 200:
            raise ValueError("该网页未提取到足够的正文内容，可能是纯前端渲染或受限页面")
        pieces = _blog_chunks(article["body_text"])
        venue = source_name or host
        host_slug = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
        digest = sha1(canonical_url.encode("utf-8")).hexdigest()[:10]
        with conn:
            # 网络请求结束后取得写锁并重查，避免并发导入重复写入。
            conn.execute("BEGIN IMMEDIATE")
            existing = _existing_article(conn, canonical_url)
            duplicate = _duplicate(conn, existing, canonical_url, embed)
            if duplicate:
                return duplicate
            pid = existing["id"] if existing else f"blog:{host_slug}:{digest}"
            safe_host = host_slug[:220]
            txt_path = path.parent / "papers" / f"blog-{safe_host}-{digest}.txt"
            eligible = _store_article(conn, pid, canonical_url, venue, source_name,
                                      article, txt_path, pieces)

        stored = _embed_chunks(conn, eligible) if embed and eligible else 0
    return dict(status="ok", result="added", paper_id=pid, title=article["title"],
                url=canonical_url, venue=venue, published=article["published"],
                total_chunks=len(pieces), embedded_chunks=stored,
                embed_status=_vector_status(len(eligible), stored, embed), local_txt=str(txt_path))
