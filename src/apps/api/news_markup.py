"""Conservative HTML boundary for archived Bugaga news."""

from urllib.parse import urlsplit

import markdown
from lxml import etree, html

TAGS = {
    "a", "abbr", "b", "blockquote", "br", "caption", "code", "dd", "div", "dl", "dt", "em",
    "figure", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p", "pre",
    "s", "small", "span", "strong", "sub", "sup", "table", "tbody", "td", "th", "thead", "tr", "u", "ul",
}
DROP = {"script", "style", "object", "iframe", "svg", "math", "template"}
CLASSES = {"article-note", "important-note", "article-faq-item", "article-sources", "article-list"}
NUMERIC_ATTRIBUTES = {
    "img": ("width", "height"),
    "td": ("colspan", "rowspan"),
    "th": ("colspan", "rowspan"),
    "ol": ("start",),
}


def _fragment(value):
    try:
        return html.fragment_fromstring(value, create_parent="div")
    except (etree.ParserError, TypeError, ValueError):
        return html.Element("div")


def _safe_url(value, *, image=False):
    if not value or value.startswith("//") or any(char.isspace() or char == "\\" or ord(char) < 32 for char in value):
        return False
    try:
        parts = urlsplit(value)
        if parts.username is not None or parts.password is not None:
            return False
        if not parts.scheme:
            return bool(parts.path) or (not image and bool(parts.fragment))
        if parts.scheme in {"http", "https"}:
            return bool(parts.hostname)
        return not image and parts.scheme == "mailto"
    except ValueError:
        return False


def clean_news_html(value):
    fragment = _fragment(value)
    for node in list(fragment.iterdescendants()):
        if not isinstance(node.tag, str):
            node.getparent().remove(node)
            continue
        if node.tag in DROP:
            node.drop_tree()
            continue
        if node.tag not in TAGS:
            node.drop_tag()
            continue
        attrs = dict(node.attrib)
        node.attrib.clear()
        if node.tag == "a" and _safe_url(attrs.get("href")):
            node.set("href", attrs["href"])
        if node.tag == "img":
            if not _safe_url(attrs.get("src"), image=True):
                node.drop_tree()
                continue
            node.set("src", attrs["src"])
            node.set("alt", attrs.get("alt", ""))
        if attrs.get("class") in CLASSES:
            node.set("class", attrs["class"])
        for attr in NUMERIC_ATTRIBUTES.get(node.tag, ()):
            value = attrs.get(attr, "")
            if value.isascii() and value.isdecimal() and len(value) <= 4:
                node.set(attr, value)
    return html.tostring(fragment, encoding="unicode")[5:-6]


def plain_text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(_fragment(clean_news_html(value)).text_content().split())[:limit]


def render_news_markdown(source):
    return clean_news_html(markdown.markdown(source, extensions=("tables", "fenced_code", "sane_lists")))
