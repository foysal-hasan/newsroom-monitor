"""Reads RSS 2.0, RSS 1.0 and Atom. Feeds come from strangers, so `read_feed` runs in a limited child process."""

from __future__ import annotations

import base64
import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from foundation.domain.errors import InvalidInput

MAX_ENTRIES = 200
MAX_MARKUP = 50_000  # of one title or summary, before tags are removed
MAX_GUID, MAX_TITLE, MAX_SUMMARY, MAX_LINK = 500, 500, 5000, 2000
PIECE = 65_536
WEB_PAGE = "This is a web page, not a feed. Look for a link named RSS, Atom or feed on that site."
NO_DTD = "The feed contains a DTD, which is not allowed."
_HIDDEN = re.compile(r"<(/?)(script|style)\b[^<>]*>", re.I)
_TAG = re.compile(r"</?[a-zA-Z!][^<>]*>")


class _PlainTree(ET.TreeBuilder):
    """Feeds need no DTD. Refusing one stops entity expansion and references to outside files."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise InvalidInput(NO_DTD)


def read_feed(encoded: str) -> dict[str, Any]:
    """Takes the file as base64 and returns the title and the newest entries as plain JSON."""
    root = _parse(base64.b64decode(encoded))
    kind = _local(root)
    if kind not in ("rss", "rdf", "feed"):
        raise InvalidInput("This is not an RSS or Atom feed.")
    channel = root if kind == "feed" else _child(root, "channel")
    title = _text(_child(channel, "title")) if channel is not None else ""
    entries = [e for node in root.iter() if _local(node) in ("item", "entry") and (e := _entry(node))]
    entries.sort(key=lambda e: e["published"] or "9999", reverse=True)  # Entries without a date count as new.
    return {"title": title[:MAX_TITLE], "entries": entries[:MAX_ENTRIES]}


def _parse(data: bytes) -> ET.Element:
    if b"\x00" in data:
        raise InvalidInput("The feed must be UTF-8 or another encoding that is a superset of ASCII.")
    if re.match(rb"\s*(?:\xef\xbb\xbf)?(?:<!DOCTYPE\s+html|<html)\b", data[:1000], re.I):
        raise InvalidInput(WEB_PAGE)
    if re.search(rb"<!(?:DOCTYPE|ENTITY)", data, re.I):
        raise InvalidInput(NO_DTD)
    parser = ET.XMLParser(target=_PlainTree())  # noqa: S314
    data = data.strip()
    try:
        for start in range(0, len(data), PIECE):
            parser.feed(data[start : start + PIECE])
        root: ET.Element = parser.close()
    except (ET.ParseError, LookupError, ValueError) as e:
        raise InvalidInput("This is not a valid XML file.") from e
    return root


def _local(node: ET.Element) -> str:
    return node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""


def _child(node: ET.Element, *names: str) -> ET.Element | None:
    return next((child for name in names for child in node if _local(child) == name), None)


def _entry(node: ET.Element) -> dict[str, Any] | None:
    title = _text(_child(node, "title"))
    summary = _text(_child(node, "description", "summary", "content", "encoded"))
    if not title and not summary:
        return None
    links = (c for c in node if _local(c) == "link" and c.get("rel", "alternate") == "alternate")
    link = next(links, None)
    url = safe_link((link.get("href") or link.text or "") if link is not None else "")
    when = _child(node, "updated", "pubdate", "published", "date")
    published = parse_date(when.text or "") if when is not None else None
    guid = _text(_child(node, "guid", "id")) or url or title
    return {
        "guid": guid[:MAX_GUID], "title": (title or summary[:90])[:MAX_TITLE], "summary": summary[:MAX_SUMMARY],
        "url": url, "published": published.isoformat() if published else None,
    }


def _text(node: ET.Element | None) -> str:
    """Plain text of an element whose content may be escaped HTML."""
    if node is None:
        return ""
    raw = html.unescape("".join(_first(node.itertext(), MAX_MARKUP)))
    raw = html.unescape(_TAG.sub(" ", "".join(_visible(raw))))
    return re.sub(r" ([.,;:!?])", r"\1", " ".join(raw.split()))


def _first(parts: Iterator[str], limit: int) -> Iterator[str]:
    for part in parts:
        yield part[:limit]
        limit -= len(part)
        if limit <= 0:
            return


def _visible(raw: str) -> Iterator[str]:
    """Everything outside scripts and styles. One that is never closed hides the rest."""
    start, inside = 0, ""
    for tag in _HIDDEN.finditer(raw):
        closes, name = bool(tag[1]), tag[2].lower()
        if not inside and not closes:
            yield raw[start : tag.start()]
            inside = name
        elif closes and name == inside:
            start, inside = tag.end(), ""
            yield " "
    if not inside:
        yield raw[start:]


def parse_date(value: str) -> datetime | None:
    value = value.strip()[:100]
    for parse in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            found = parse(value)
            return (found if found.tzinfo else found.replace(tzinfo=UTC)).astimezone(UTC)
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    return None


def safe_link(url: str) -> str:
    """The address if it is http or https, otherwise nothing. Blocks javascript: and file: links."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and bool(parts.hostname) and len(url) <= MAX_LINK
    except ValueError:
        return ""
    return url if good else ""
