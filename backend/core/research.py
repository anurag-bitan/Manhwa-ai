"""Gather background about a manhwa chapter from free public sources.

Sources (all free, no API key):
- AniList GraphQL: series synopsis, genres, main characters.
- Wikipedia: series background.
- The series' Fandom wiki: the chapter's own page, when one exists.
- Gemini Google Search grounding: only works with a paid / Vertex setup; on a
  free API key it fails fast and is skipped.

Gemini then condenses everything into a short "brief" that the narration step
uses for correct names, context and tone. The brief is background only: the
narration must still describe what the panels show.
"""

from __future__ import annotations

import html
import logging
import threading
import time
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests

from core.config import settings


logger = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "manhwa-ai/1.0 (chapter research)"}
_TIMEOUT = 10
_MAX_SOURCE_CHARS = 4000


def _clean_text(text: str, limit: int = _MAX_SOURCE_CHARS) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _slugs(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    if not words:
        return []
    hyphen = "-".join(words)
    joined = "".join(words)
    return list(dict.fromkeys([hyphen, joined]))


# ---------------------------------------------------------------- sources


def fetch_anilist(name: str) -> dict[str, Any] | None:
    query = """
    query ($search: String) {
      Media(search: $search, type: MANGA) {
        siteUrl
        title { romaji english }
        description(asHtml: false)
        genres
        characters(sort: ROLE, perPage: 10) { edges { role node { name { full } } } }
      }
    }"""
    response = requests.post(
        "https://graphql.anilist.co",
        json={"query": query, "variables": {"search": name}},
        headers=_HEADERS,
        timeout=_TIMEOUT,
    )
    media = (response.json().get("data") or {}).get("Media")
    if not media:
        return None
    title = media["title"].get("english") or media["title"].get("romaji") or name
    characters = [
        f"{edge['node']['name']['full']} ({edge['role'].lower()})"
        for edge in media["characters"]["edges"]
    ]
    text = (
        f"Title: {title}. Genres: {', '.join(media.get('genres') or [])}. "
        f"Characters (romanized names): {', '.join(characters)}. "
        f"Synopsis: {_clean_text(media.get('description') or '')}"
    )
    return {"source": "AniList", "url": media.get("siteUrl"), "text": text}


def fetch_wikipedia(name: str) -> dict[str, Any] | None:
    search = requests.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "list": "search",
            "srsearch": f"{name} manhwa",
            "srlimit": 1,
            "format": "json",
        },
        headers=_HEADERS,
        timeout=_TIMEOUT,
    ).json()
    hits = search.get("query", {}).get("search", [])
    if not hits:
        return None
    title = hits[0]["title"]
    summary = requests.get(
        "https://en.wikipedia.org/api/rest_v1/page/summary/" + title.replace(" ", "_"),
        headers=_HEADERS,
        timeout=_TIMEOUT,
    ).json()
    extract = summary.get("extract")
    if not extract:
        return None
    url = summary.get("content_urls", {}).get("desktop", {}).get("page")
    return {"source": "Wikipedia", "url": url, "text": _clean_text(extract)}


def _fandom_page_text(host: str, title: str) -> str:
    parsed = requests.get(
        f"https://{host}/api.php",
        params={
            "action": "parse",
            "page": title,
            "prop": "text",
            "redirects": 1,
            "format": "json",
        },
        headers=_HEADERS,
        timeout=_TIMEOUT,
    ).json()
    page_html = parsed.get("parse", {}).get("text", {}).get("*", "")
    # Drop navigation boxes, tables and references before stripping tags.
    page_html = re.sub(
        r"<(table|aside|nav|style|script|sup)[^>]*>.*?</\1>", " ", page_html, flags=re.S
    )
    return _clean_text(page_html)


def _fandom_candidates(titles: list[str], chapter: str, season: str) -> list[str]:
    """Rank search hits: exact "Chapter N" first; skip spin-off / anime variants."""
    exact = re.compile(rf"^(chapter|episode)\s*{re.escape(chapter)}$", re.I)
    loose = re.compile(rf"\bchapter\s*{re.escape(chapter)}\b", re.I)
    ranked = [t for t in titles if exact.match(t) and t.lower().startswith("chapter")]
    ranked += [t for t in titles if exact.match(t) and t not in ranked]
    ranked += [t for t in titles if loose.search(t) and "(" not in t and t not in ranked]
    if season.strip():
        seasonal = [t for t in ranked if re.search(rf"season\s*{re.escape(season.strip())}", t, re.I)]
        ranked = seasonal + [t for t in ranked if t not in seasonal]
    return ranked


def fetch_fandom_chapter(name: str, chapter: str, season: str = "") -> dict[str, Any] | None:
    """Find the series' Fandom wiki and the chapter's own page on it."""
    chapter = chapter.strip().lstrip("0") or ("0" if chapter.strip() else "")
    if not chapter:
        return None
    direct = [f"Chapter {chapter}"] + (["Prologue"] if chapter == "0" else [])
    for slug in _slugs(name):
        host = f"{slug}.fandom.com"
        titles = list(direct)
        try:
            search = requests.get(
                f"https://{host}/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": f"Chapter {chapter}",
                    "srlimit": 10,
                    "format": "json",
                },
                headers=_HEADERS,
                timeout=_TIMEOUT,
            )
            if search.status_code != 200 or "json" not in search.headers.get("content-type", ""):
                continue  # no wiki under this name
            hits = [hit["title"] for hit in search.json().get("query", {}).get("search", [])]
        except (requests.RequestException, ValueError):
            continue
        titles += [t for t in _fandom_candidates(hits, chapter, season) if t not in titles]

        for title in titles[:4]:
            try:
                text = _fandom_page_text(host, title)
            except (requests.RequestException, ValueError):
                continue
            text = re.sub(r"THIS ARTICLE IS A STUB.*?\]", " ", text, flags=re.I | re.S).strip()
            if len(text) < 120:
                continue
            url = f"https://{host}/wiki/{title.replace(' ', '_')}"
            return {"source": f"Fandom ({host}: {title})", "url": url, "text": text}
    return None


_search_blocked_until = 0.0


def fetch_search_grounded(name: str, season: str, chapter: str, genre: str) -> dict[str, Any] | None:
    """Google Search via Gemini. A free API key has no quota for it, so after a
    refusal skip it for an hour instead of spending a request every time."""
    global _search_blocked_until
    if time.time() < _search_blocked_until:
        return None
    from core.gemini_client import fetch_grounded_context

    result = fetch_grounded_context(name, season=season, chapter_number=chapter, genre=genre)
    if not result.get("grounded"):
        _search_blocked_until = time.time() + 3600
        return None
    return {"source": "Google Search (Gemini)", "url": None, "text": result["context"]}


# ---------------------------------------------------------------- brief


def _empty_brief() -> dict[str, Any]:
    return {
        "intro_blurb": "",
        "series_summary": "",
        "chapter_summary": "",
        "characters": [],
        "tone": "",
        "sources": [],
    }


def gather_sources(name: str, season: str = "", chapter: str = "", genre: str = "") -> list[dict[str, Any]]:
    jobs = {
        "anilist": lambda: fetch_anilist(name),
        "wikipedia": lambda: fetch_wikipedia(name),
        "fandom": lambda: fetch_fandom_chapter(name, chapter, season),
        "search": lambda: fetch_search_grounded(name, season, chapter, genre),
    }
    sources: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {key: pool.submit(job) for key, job in jobs.items()}
        for key, future in futures.items():
            try:
                found = future.result(timeout=_TIMEOUT * 3)
            except Exception as exc:  # network errors, bad JSON, quota
                logger.warning("Research source %s failed: %s", key, str(exc)[:200])
                continue
            if found and found.get("text"):
                sources.append(found)
    return sources


_CACHE_TTL_SECONDS = 6 * 60 * 60
_cache: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()


def build_brief(
    name: str,
    *,
    season: str = "",
    chapter: str = "",
    genre: str = "",
) -> dict[str, Any]:
    """Cached research brief (the upload preview and the pipeline share it)."""
    key = (name.strip().lower(), season.strip(), chapter.strip(), genre.strip().lower())
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL_SECONDS:
            return dict(hit[1])
    brief = _build_brief_uncached(name, season=season, chapter=chapter, genre=genre)
    if brief.get("sources"):
        with _cache_lock:
            _cache[key] = (now, brief)
    return dict(brief)


def _build_brief_uncached(
    name: str,
    *,
    season: str = "",
    chapter: str = "",
    genre: str = "",
) -> dict[str, Any]:
    """Return a condensed research brief; never raises."""
    name = name.strip()
    if not name or not settings.research_enabled:
        return _empty_brief()

    sources = gather_sources(name, season, chapter, genre)
    if not sources:
        return _empty_brief()

    brief = _empty_brief()
    brief["sources"] = [{"source": s["source"], "url": s.get("url")} for s in sources]

    from core.gemini_client import condense_research

    try:
        condensed = condense_research(
            name=name,
            season=season,
            chapter=chapter,
            genre=genre,
            source_texts=[f"[{s['source']}]\n{s['text']}" for s in sources],
        )
        for key in ("intro_blurb", "series_summary", "chapter_summary", "tone"):
            brief[key] = str(condensed.get(key) or "").strip()
        characters = condensed.get("characters") or []
        brief["characters"] = [
            {"name": str(c.get("name", "")).strip(), "role": str(c.get("role", "")).strip()}
            for c in characters
            if isinstance(c, dict) and c.get("name")
        ][:12]
    except Exception as exc:
        logger.warning("Could not condense research for %s: %s", name, str(exc)[:200])
        # Fall back to the first source's raw text.
        first = sources[0]["text"]
        brief["series_summary"] = first[:600]
        brief["intro_blurb"] = " ".join(first.split()[:50])

    return brief


def brief_as_prompt_text(brief: dict[str, Any]) -> str:
    """Render a brief for inclusion in the narration prompt."""
    if not brief or not any(brief.get(k) for k in ("series_summary", "chapter_summary", "characters")):
        return "No research available."
    parts = []
    if brief.get("series_summary"):
        parts.append(f"Series: {brief['series_summary']}")
    if brief.get("chapter_summary"):
        parts.append(f"This chapter (from a fan wiki): {brief['chapter_summary']}")
    if brief.get("characters"):
        people = "; ".join(
            f"{c['name']} ({c['role']})" if c.get("role") else c["name"]
            for c in brief["characters"]
        )
        parts.append(f"Characters: {people}")
    if brief.get("tone"):
        parts.append(f"Tone: {brief['tone']}")
    return "\n".join(parts)
