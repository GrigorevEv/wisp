"""Проверка и сериализация статического HTML, предложенного для выделения."""
import html
from html.parser import HTMLParser
from urllib.parse import urlsplit


BLOCKS = set("address article aside blockquote dd details div dl dt figure figcaption h1 h2 h3 h4 h5 h6 hr "
             "li ol p pre section summary table ul".split())
INLINE = set("a abbr b bdi bdo br caption cite code col colgroup data del dfn em i ins kbd mark q rp rt ruby "
             "s samp small span strong sub sup tbody td tfoot th thead time tr u var wbr".split())
VOID = {"br", "col", "hr", "wbr"}
ATTRIBUTES = {
    "a": {"href"}, "th": {"scope", "colspan", "rowspan"}, "td": {"colspan", "rowspan"},
    "ol": {"start", "type", "reversed"}, "li": {"value"}, "details": {"open"}, "time": {"datetime"},
    "col": {"span"}, "colgroup": {"span"}, "data": {"value"},
}


class Fragment(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []
        self.block = False
        self.feed(markup)
        self.close()
        if self.stack:
            raise ValueError("В правке не закрыт тег " + self.stack[-1] + ".")
        self.html = "".join(self.parts)
        if markup and not self.html.strip():
            raise ValueError("В правке ожидается содержимое HTML.")

    def handle_starttag(self, tag, attrs):
        if tag not in BLOCKS and tag not in INLINE:
            raise ValueError(f"В правке недоступен тег {tag}.")
        self.block |= tag in BLOCKS
        opening = "<" + tag
        for name, value in attrs:
            if name not in {"class", "lang", "dir", "title", "aria-label"} and name not in ATTRIBUTES.get(tag, ()):
                raise ValueError(f"В правке недоступен атрибут {name}.")
            value = value or ""
            if name == "href":
                value = value.strip()
                if any(ord(c) < 32 for c in value) or urlsplit(value).scheme.lower() not in ("", "http", "https", "mailto"):
                    raise ValueError("В правке недоступен этот тип ссылки.")
            opening += f' {name}="{html.escape(value, quote=True)}"'
        self.parts.append(opening + ">")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError(f"В правке неверно закрыт тег {tag}.")
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(html.escape(data, quote=False))

    def handle_decl(self, decl):
        raise ValueError("В правке ожидается фрагмент HTML.")
