# -*- coding: utf-8 -*-
"""阅读语料的互联网检索（尽力而为）。

智能出题需要给模型提供近 5 年、适合中学生的英文文章线索。这里使用公开搜索结果页
抓取标题、摘要与链接，不抓取文章正文，也不做任何登录/付费内容访问：
- 优先 Bing，失败或为空时回退 DuckDuckGo；
- 网络不可用、被拦截或解析失败时返回空列表，由提示词回退到「基于主题原创改编」。

检索结果只作为提示词素材，最终仍需教师核对出处与适用性。
"""
import html as html_lib
import logging
import re
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_log = logging.getLogger("gradelogy.paper_search")

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_TIMEOUT = 6
_MAX_PER_QUERY = 4
_MAX_DIRECTIONS = 3


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _fetch(url, timeout=_TIMEOUT):
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.6",
        "Accept": "text/html,application/xhtml+xml",
    })
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read(700000).decode("utf-8", "replace")


def _clean_text(raw, keep=360):
    text = re.sub(r"<[^>]+>", "", raw or "")
    text = html_lib.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:keep]


def _decode_ddg_link(href):
    href = html_lib.unescape(href or "")
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href:
        query = urllib.parse.urlparse(href).query
        target = urllib.parse.parse_qs(query).get("uddg")
        if target:
            return urllib.parse.unquote(target[0])
    return href


def _parse_bing(html):
    results = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, re.S):
        match = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not match:
            continue
        snippet = ""
        para = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        if para:
            snippet = _clean_text(para.group(1))
        results.append({
            "title": _clean_text(match.group(2), 160),
            "url": html_lib.unescape(match.group(1)),
            "snippet": snippet,
        })
        if len(results) >= _MAX_PER_QUERY:
            break
    return results


def _parse_ddg(html):
    anchors = re.findall(
        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
    snippets = re.findall(
        r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', html, re.S)
    results = []
    for index, (href, title) in enumerate(anchors[:_MAX_PER_QUERY]):
        results.append({
            "title": _clean_text(title, 160),
            "url": _decode_ddg_link(href),
            "snippet": _clean_text(snippets[index]) if index < len(snippets) else "",
        })
    return results


def _providers(query):
    quoted = urllib.parse.quote_plus(query)
    return (
        ("bing", "https://www.bing.com/search?q=" + quoted + "&count=10&setlang=en"),
        ("ddg", "https://html.duckduckgo.com/html/?q=" + quoted),
    )


def search_articles(keywords, limit=_MAX_PER_QUERY, timeout=_TIMEOUT):
    """按关键词检索近期英文文章线索，失败返回空列表。"""
    if not keywords:
        return []
    query = " ".join(str(word).strip() for word in keywords if str(word).strip())
    if not query:
        return []
    query += " middle school reading article 2022 2023 2024 2025"
    for name, url in _providers(query):
        try:
            html = _fetch(url, timeout=timeout)
            results = _parse_bing(html) if name == "bing" else _parse_ddg(html)
        except Exception as exc:
            _log.info("阅读素材检索失败 provider=%s query=%s error=%s", name, query[:120], exc)
            continue
        if results:
            return results[:limit]
    return []


def _direction_keywords(direction):
    if isinstance(direction, dict):
        keywords = direction.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [keywords]
        theme = direction.get("theme") or ""
        return [str(item).strip() for item in keywords if str(item).strip()] or ([theme] if theme else [])
    return [str(direction).strip()] if direction else []


def search_for_directions(directions, limit=_MAX_DIRECTIONS):
    """并行检索蓝图给出的阅读主题，按 URL 去重后返回文章线索列表。"""
    if not isinstance(directions, (list, tuple)):
        return []
    tasks = [(_direction_keywords(item)) for item in directions[:_MAX_DIRECTIONS]]
    tasks = [words for words in tasks if words]
    if not tasks:
        return []
    results, seen = [], set()
    with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as pool:
        for items in pool.map(lambda words: search_articles(words), tasks):
            for item in items or []:
                url = item.get("url") or ""
                if url and url in seen:
                    continue
                if url:
                    seen.add(url)
                results.append(item)
    return results[:limit * _MAX_PER_QUERY]
