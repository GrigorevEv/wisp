"""Диапазоны исходного HTML. Исходник заметки никогда не сериализуется из DOM."""
import hashlib
import html
import json
import re
import uuid
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Optional

if __package__:
    from .selection_markup import Fragment
    from .codex_adapter import validate
else:
    from selection_markup import Fragment
    from codex_adapter import validate


VOID = set("area base br col embed hr img input link meta param source track wbr".split())
BLOCK = set("p li dt dd pre h1 h2 h3 h4 h5 h6 th td blockquote figcaption section div figure".split())
HIDDEN = {"script", "style", "svg", "footer", "textarea", "template", "button", "select"}
TOKEN = re.compile(r"&(?:#[xX][0-9A-Fa-f]+;?|#\d+;?|[A-Za-z][A-Za-z0-9]*;?)|\r\n?|[^&\r]+|&")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def visible(raw):
    return html.unescape(raw.replace("\r\n", "\n").replace("\r", "\n"))


def offset(raw, units):
    if type(units) is not int or units < 0:
        raise ValueError("Недопустимое смещение выделения.")
    for token in TOKEN.finditer(raw):
        if not units:
            return token.start()
        decoded = visible(token[0])
        width = len(decoded.encode("utf-16-le")) // 2
        if units < width:
            if token[0] == decoded:
                prefix = decoded.encode("utf-16-le")[:units * 2].decode("utf-16-le")
                return token.start() + len(prefix)
            break
        units -= width
    if units == 0:
        return len(raw)
    raise ValueError("Граница выделения не совпала с символом.")


@dataclass(eq=False)
class Element:
    tag: str
    start: int
    opening: str
    ident: str
    wrap: bool
    widget_group: bool = False
    end: int = 0


@dataclass
class Run:
    start: int
    end: int
    stack: tuple


class Conflict(ValueError):
    def __init__(self, fresh=None):
        super().__init__("Фрагмент изменился. Повторите запрос." if fresh else
                         "Фрагмент исчез или найден несколько раз. Выделите его заново.")
        self.fresh = fresh


@dataclass
class Span:
    revision: str
    start: int
    raw: str
    anchor: str
    left: str
    right: str
    quote: str
    unique: bool
    local_start: int
    local_revision: str
    text_range: bool
    only_raw: bool

    def locate(self, doc):
        if self.revision == doc.revision:
            return self.start, self.start + len(self.raw)
        lo, hi = doc.scope(self.anchor)
        area = doc.source[lo:hi]
        if digest(area.partition('<footer class="foot">')[0]) == self.local_revision:
            start = lo + self.local_start
            if doc.source.startswith(self.raw, start):
                return start, start + len(self.raw)
        pattern = self.left + self.raw + self.right
        index = area.find(pattern)
        if self.unique and index >= 0 and area.find(pattern, index+1) < 0:
            start = lo + index + len(self.left)
            end = start + len(self.raw)
            if not self.text_range or doc.address(start,end) and doc.text(start,end) == self.quote:
                return start, end
        # Посторонняя правка внутри того же абзаца могла изменить одно из окружений.
        if self.text_range and self.only_raw and area.count(self.raw) == 1:
            pos = area.index(self.raw)
            end = pos + len(self.raw)
            if ((self.left and area[:pos].endswith(self.left)) or (self.right and area[end:].startswith(self.right))):
                if doc.address(lo+pos,lo+end) and doc.text(lo+pos,lo+end) == self.quote:
                    return lo+pos, lo+end
        fresh = None
        if self.unique and index < 0 and self.left and self.right:
            # Две устойчивые границы одного блока позволяют показать обновлённую фразу.
            candidates = []
            for match in re.finditer(re.escape(self.left), area):
                a = match.end()
                b = area.find(self.right, a)
                if b <= a or re.search(r"</?(?:p|section|div|li)\b", area[a:b], re.I):
                    continue
                quote = doc.text(lo+a, lo+b)
                if quote.strip() and doc.address(lo+a, lo+b):
                    candidates.append(doc.span(lo+a, lo+b, quote))
            if len(candidates) == 1:
                fresh = candidates[0]
        raise Conflict(fresh)


class Document(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.revision = digest(source)
        self.lines = [0, *(m.end() for m in re.finditer("\n", source))]
        self.stack = []
        self.elements = []
        self.runs = {}
        self.widgets = {}
        self.last = None
        self.feed(source)
        self.close()

    def pos(self):
        row, column = self.getpos()
        return self.lines[row-1] + column

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("input", "button", "select", "textarea") and attrs.get("type") != "hidden":
            containers = []
            for parent in reversed(self.stack):
                if parent.wrap:
                    group = next((e for e in containers if e.widget_group), next(iter(containers), None))
                    if group:
                        self.widgets[group.start] = group
                    break
                if parent.widget_group or parent.tag in ("section", "div"):
                    containers.append(parent)
        if tag in VOID:
            return
        el = Element(tag, self.pos(), self.get_starttag_text(), attrs.get("id", ""),
                     tag == "div" and "wrap" in (attrs.get("class") or "").split(),
                     tag in ("form", "fieldset") or "wg" in (attrs.get("class") or "").split())
        self.stack.append(el)
        self.elements.append(el)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop().end = self.pos() + len(self.get_starttag_text())

    def handle_endtag(self, tag):
        for index in range(len(self.stack)-1, -1, -1):
            if self.stack[index].tag == tag:
                end = self.source.index(">", self.pos()) + 1
                for item in self.stack[index:]:
                    item.end = end
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not any(e.wrap for e in self.stack) or any(e.tag in HIDDEN for e in self.stack):
            return
        start = self.pos()
        end = start + len(data)
        if self.last and self.last.end == start:
            self.last.end = end
        else:
            self.last = Run(start, end, tuple(self.stack))
            self.runs[start] = self.last

    def handle_entityref(self, name):
        start = self.pos()
        length = len(name) + 1
        self.handle_data(self.source[start:start+length+int(self.source[start+length:start+length+1] == ";")])

    def handle_charref(self, name):
        self.handle_entityref("#" + name)

    def scope(self, anchor):
        matches = [e for e in self.elements if (e.ident == anchor if anchor else e.wrap) and e.end]
        if len(matches) != 1:
            raise Conflict()
        return matches[0].start, matches[0].end

    def text(self, start, end):
        return "".join(visible(self.source[max(start,r.start):min(end,r.end)]) for r in self.runs.values()
                       if r.end > start and r.start < end)

    def marked(self, start, end, fragment=None):
        parts = []
        cursor = start
        marks = [(r.start, f"<!--wisp-text:{r.start}-->") for r in self.runs.values() if start <= r.start < end]
        for el in self.widgets.values():
            if el.end and start <= el.start < end:
                marks.append((el.start + len(el.opening) - 1, f' data-wisp-widget="{el.start}"'))
        if fragment:
            a, b = fragment
            marks.extend(((a, "<!--wisp-fragment-start-->"), (b, "<!--wisp-fragment-end-->")))
        for pos, marker in sorted(marks):
            parts.extend((self.source[cursor:pos], marker))
            cursor = pos
        return "".join(parts) + self.source[cursor:end]

    def address(self, start, end):
        first = next((r for r in self.runs.values() if r.start <= start < r.end), None)
        last = next((r for r in self.runs.values() if r.start < end <= r.end), None)
        if not first or not last:
            return None
        def point(run, pos):
            return [run.start, len(visible(self.source[run.start:pos]).encode("utf-16-le")) // 2]
        return {"start": point(first, start), "end": point(last, end)}

    def enclosing(self, start, end):
        return [e for e in self.elements if e.start <= start and end <= e.end]

    def block_at(self, pos):
        return next(e for e in reversed(self.enclosing(pos, pos+1)) if e.tag in BLOCK)

    def span(self, start, end, quote=None):
        shared = self.enclosing(start, end)
        anchor = next((e.ident for e in reversed(shared) if e.ident and e.tag == "section"), "")
        lo, hi = self.scope(anchor)
        left_bound = self.block_at(start).start
        right_bound = self.block_at(max(start, end-1)).end
        left = self.source[max(lo, left_bound, start-96):start]
        right = self.source[end:min(hi, right_bound, end+96)]
        raw = self.source[start:end]
        pattern = left + raw + right
        area = self.source[lo:hi]
        return Span(self.revision, start, raw, anchor, left, right,
                    self.text(start, end) if quote is None else quote,
                    area.find(pattern) == area.rfind(pattern), start-lo,
                    digest(area.partition('<footer class="foot">')[0]),
                    self.address(start,end) is not None, area.count(raw) == 1)

    def select(self, data):
        if not isinstance(data, dict) or self.revision != data.get("revision"):
            raise Conflict()
        if "widget" in data:
            pos = data["widget"]
            widget = self.widgets.get(pos) if type(pos) is int else None
            if not widget or not widget.end:
                raise ValueError("Виджет не найден в исходнике.")
            return self.span(pos, widget.end, self.source[pos:widget.end])
        points = []
        for name in ("start", "end"):
            addr = data.get(name)
            if not isinstance(addr, list) or len(addr) != 2 or type(addr[0]) is not int or addr[0] not in self.runs:
                raise ValueError("Недопустимая граница выделения.")
            run = self.runs[addr[0]]
            points.append(run.start + offset(self.source[run.start:run.end], addr[1]))
        start, end = points
        quote = self.text(start, end)
        if not quote.strip() or quote != data.get("quote") or any(
                start < e.start < end for e in self.elements if e.tag in HIDDEN):
            raise ValueError("Выделение не совпало с исходником.")
        return self.span(start, end, quote)


def reply(data):
    # Прежний контейнер Codex может завершать запрос во время обновления Compose.
    if isinstance(data, dict) and set(data) == {"action", "text", "diagram"}:
        action, text, diagram = data["action"], data["text"], data["diagram"]
        if not isinstance(text, str):
            raise ValueError("Неверный формат ответа Codex.")
        if action == "answer" and diagram is None:
            data = dict(message=text, edit=None)
        elif action == "replace" and diagram is None:
            data = dict(message=text or "Выделенный текст удалён.", edit=dict(html=html.escape(text), after_block=False))
        elif action in ("replace_diagram", "append_diagram"):
            data = dict(message=text, edit=dict(caption=text, diagram=diagram, after_block=action == "append_diagram"))
    result = validate(data)
    patch = result["edit"]
    if patch and "html" in patch:
        Fragment(patch["html"])
    return result


def diagram_html(source, diagram, caption):
    ident = "svg-chat-" + uuid.uuid4().hex
    while ident in source:
        ident = "svg-chat-" + uuid.uuid4().hex
    names = diagram["nodes"]
    edges = [{"f": "n%d" % edge["start"], "t": "n%d" % edge["end"], "lab": edge["label"]}
             for edge in diagram["edges"]]
    kind = diagram["kind"]
    if kind == "flow":
        nodes = {"n%d" % i: {"t": name, "k": "core", "x": 280, "y": 60+110*i, "w": 360}
                 for i, name in enumerate(names)}
        data = {"vw": 560, "vh": 120+110*(len(names)-1), "nodes": nodes, "edges": edges, "legend": False}
    else:
        data = {"parts": [{"id": "n%d" % i, "t": name} for i, name in enumerate(names)],
                "msgs": edges, "legend": False}
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    label = html.escape(caption)
    figure = (f'<figure data-wisp-figure="{ident}"><figcaption>{label}</figcaption>'
              f'<div class="svg-scroll"><svg class="dia" id="{ident}" role="img" aria-label="{label}"></svg></div>'
              f'<script type="application/json" data-wisp-kind="{kind}" id="{ident}-data">{payload}</script>'
              f'<script>document.addEventListener("DOMContentLoaded",function(){{'
              f'WIKI.{kind}("{ident}",JSON.parse(document.getElementById("{ident}-data").textContent))'
              f'}});</script></figure>')
    return ident, figure


@dataclass
class Edit:
    source: str
    target: Optional[Span]
    inverse: Span
    original: str
    diagram_id: str
    selection_offset: int = 0

    def undo(self, doc):
        a, b = self.inverse.locate(doc)
        return doc.source[:a] + self.original + doc.source[b:]


def after_block(doc, end):
    block = doc.block_at(end-1)
    if block.wrap or block.tag in ("li", "th", "td", "section"):
        return doc.source.rindex("</", block.start, block.end)
    return block.end


def edit(doc, target, result):
    patch = reply(result)["edit"]
    if patch is None:
        raise ValueError("Ответ на вопрос не меняет заметку.")
    start, end = target.locate(doc)
    selected_start = start
    ident = ""
    if "html" in patch:
        fragment = Fragment(patch["html"])
        value, block = fragment.html, fragment.block
    else:
        ident, value = diagram_html(doc.source, patch["diagram"], patch["caption"])
        block = True
    if patch["after_block"]:
        start = end = after_block(doc, end)
        prefix = suffix = ""
    else:
        if block:
            # Целый абзац заменяем вместе с обёрткой, чтобы вокруг таблицы не осталось пустых абзацев.
            paragraph = next((e for e in reversed(doc.enclosing(start,end)) if e.tag == "p"), None)
            if paragraph:
                closing = doc.source.rfind("</", paragraph.start, paragraph.end)
                if not (doc.source[paragraph.start+len(paragraph.opening):start].strip()
                        or doc.source[end:closing].strip()):
                    start, end = paragraph.start, paragraph.end
        left = [e for e in doc.enclosing(start, start) if e.start < start < e.end]
        right = [e for e in doc.enclosing(end, end) if e.start < end < e.end]
        common = 0
        for first, last in zip(left, right):
            if first is not last:
                break
            common += 1
        if block:
            # Блочная разметка разрывает абзац и строчные обёртки. Ячейка или пункт списка владеют схемой.
            containers = {"div", "section", "li", "td", "th", "blockquote"}
            common = next((i+1 for i in range(common-1, -1, -1) if left[i].tag in containers), 0)
        prefix = "".join(f"</{e.tag}>" for e in reversed(left[common:]))
        suffix = "".join(re.sub(r"""\s+id\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", "", e.opening,
                                flags=re.I) if e in left else e.opening for e in right[common:])
        if not block:
            # Текст находится в первом затронутом блоке, затем восстанавливается разметка справа.
            suffix = prefix + suffix
            prefix = ""
    replacement = prefix + value + suffix
    revised = Document(doc.source[:start] + replacement + doc.source[end:])
    inverse = revised.span(start, start+len(replacement))
    if patch["after_block"]:
        a, b = target.locate(doc)
        active = revised.span(a, b, target.quote)
    elif value:
        active = revised.span(start+len(prefix), start+len(prefix)+len(value), patch.get("caption"))
    else:
        active = None
    return Edit(revised.source, active, inverse, doc.source[start:end], ident, max(0,selected_start-start))
