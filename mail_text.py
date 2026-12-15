"""
Text reduction shared by the Gmail client and the classifier.

Everything here reduces an email to the text that carries classification
signal: tracking-link paths and HTML markup are noise to the model and, in the
case of link tokens, often identify the recipient.
"""

import html
import logging
import re

logger = logging.getLogger(__name__)

# Matches a URL and captures scheme + host; everything after the host
# (path, query, fragment) is dropped by normalize_urls().
_URL = re.compile(r"(https?://[^/?#\s)>\]]+)[^\s)>\]]*")


# @spec INTAKE-TEXT-001, INTAKE-TEXT-002, INTAKE-TEXT-006
def normalize_urls(text: str) -> str:
    """
    Reduce every URL in text to scheme + host.

    Marketing and notification emails are full of click-tracking links whose
    paths are long opaque tokens. Those tokens frequently embed
    recipient-specific IDs that have no business being sent to a model, and
    the host alone carries all the classification signal.
    """
    return _URL.sub(r"\1", text)


# HTML detection / reduction for bodies where Gmail only offered a text/html
# part. Tag soup is "unrelated content" to a classifier; the visible text is
# what carries the signal.
_HTML_HINT = re.compile(
    r"<\s*(html|body|div|p|br|table|tr|td|span|a|img)\b", re.IGNORECASE
)
# Every pattern below must stay linear on sender-controlled input. A tag is
# "<" then anything but "<" or ">" up to ">", so a scan from an unclosed "<"
# stops at the next "<" instead of running to the end of the text.
_DROPPED_BLOCKS = ("script", "style", "head", "title")
_HTML_DROP_OPEN = re.compile(
    r"<(" + "|".join(_DROPPED_BLOCKS) + r")\b[^<>]*>", re.IGNORECASE
)
_HTML_DROP_CLOSE = {
    name: re.compile(rf"</{name}\s*>", re.IGNORECASE) for name in _DROPPED_BLOCKS
}
_HTML_BREAK = re.compile(
    r"<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table)\b[^<>]*>", re.IGNORECASE
)
_HTML_TAG = re.compile(r"<[^<>]*>")


# @spec INTAKE-TEXT-004
def looks_like_html(text: str) -> bool:
    """True if the text contains common HTML structural tags."""
    return bool(_HTML_HINT.search(text))


def _remove_comments(text: str) -> str:
    """
    Replace each <!-- ... --> with a space. Once no "-->" follows an opener,
    none follows any later opener either, so the search stops there.
    """
    out, pos = [], 0
    while (start := text.find("<!--", pos)) >= 0:
        end = text.find("-->", start + 4)
        if end < 0:
            break
        out.append(text[pos:start])
        out.append(" ")
        pos = end + 3
    out.append(text[pos:])
    return "".join(out)


def _remove_dropped_blocks(text: str) -> str:
    """
    Replace each script, style, head, or title block with a space. A kind of
    block whose closer is missing after one opener is missing after every
    later opener, so that kind is not searched for again.
    """
    out, pos, scan, closed_out = [], 0, 0, set()
    while match := _HTML_DROP_OPEN.search(text, scan):
        name = match.group(1).lower()
        scan = match.end()
        if name in closed_out:
            continue
        close = _HTML_DROP_CLOSE[name].search(text, match.end())
        if close is None:
            closed_out.add(name)
            continue
        opened_at = match.start()
        out.append(text[pos:opened_at])
        out.append(" ")
        pos = scan = close.end()
    out.append(text[pos:])
    return "".join(out)


# @spec INTAKE-TEXT-003, INTAKE-TEXT-005, INTAKE-TEXT-007, INTAKE-TEXT-008
def strip_html(text: str) -> str:
    """
    Reduce an HTML fragment to its visible text.

    Drops script/style/head blocks and comments, turns block-level closers and
    <br> into newlines, removes remaining tags, unescapes entities and
    collapses whitespace. Regex based on purpose: good enough for
    classification, no extra dependency. Runs in linear time, because the
    input is sender-controlled and not yet capped.
    """
    text = _remove_comments(text)
    text = _remove_dropped_blocks(text)
    text = _HTML_BREAK.sub("\n", text)
    text = _HTML_TAG.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v\u00a0]+", " ", text)
    text = re.sub(r" *\n[ \n]*", "\n", text)
    return text.strip()
