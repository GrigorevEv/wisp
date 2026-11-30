"""Диалоги локального сервера. Генерация проходит вне блокировки записи базы."""
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if __package__:
    from . import selection
else:
    import selection


class ChatError(ValueError):
    def __init__(self, status, message, **data):
        super().__init__(message)
        self.status = status
        self.data = dict(error=message, **data)


def remote(action, ident, data):
    base = os.environ.get("WISP_CODEX_URL")
    if not base:
        raise ChatError(503, "Сервис Codex недоступен. Запустите Wisp через Docker Compose.")
    req = Request(f"{base}/{action}/{ident}", data=json.dumps(data, ensure_ascii=False).encode(),
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=245 if action == "generate" else 2) as response:
            return json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                error = json.load(exc)["error"]
            except (KeyError, ValueError):
                error = "Сервис Codex отклонил запрос."
        raise ChatError(exc.code, error) from exc
    except (OSError, URLError) as exc:
        raise ChatError(503, "Сервис Codex недоступен. Проверьте запуск Compose.") from exc


@dataclass
class Dialog:
    page: object
    target: object
    lock: object = field(default_factory=threading.RLock)
    history: list = field(default_factory=list)
    undo: list = field(default_factory=list)
    guards: list = field(default_factory=list)
    confirmed: dict = field(default_factory=dict)
    touched: float = field(default_factory=time.monotonic)
    request: str = ""
    pending: object = None
    closed: bool = False


class Chats:
    def __init__(self, save, adapter=remote, ttl=900):
        self.save = save
        self.adapter = adapter
        self.ttl = ttl
        self.dialogs = {}
        self.lock = threading.Lock()
        self.views = OrderedDict()
        self.view_bytes = 0

    def remember(self, page, doc):
        # Снимок выданной страницы нужен, если между GET и выделением прошла чужая правка.
        size = len(doc.source.encode())
        limit = 32 * 1024 * 1024
        if size > limit:
            return
        key = (page, doc.revision)
        with self.lock:
            if key in self.views:
                self.views.move_to_end(key)
                return
            while self.view_bytes + size > limit:
                _, (_, used) = self.views.popitem(last=False)
                self.view_bytes -= used
            self.views[key] = (doc.source, size)
            self.view_bytes += size

    def close(self, ident, dialog):
        with dialog.lock:
            dialog.closed = True
            rid = dialog.request
            dialog.request = ""
            dialog.pending = None
        with self.lock:
            self.dialogs.pop(ident, None)
        if rid:
            try:
                self.adapter("cancel", rid, {})
            except ChatError:
                pass

    def expire(self):
        with self.lock:
            expired = [(k,d) for k,d in self.dialogs.items() if time.monotonic()-d.touched >= self.ttl]
        for ident, dialog in expired:
            with dialog.lock:
                if time.monotonic()-dialog.touched >= self.ttl:
                    self.close(ident, dialog)

    def state(self, dialog, doc, entry=None):
        self.remember(dialog.page, doc)
        state = {"revision": doc.revision, "canUndo": bool(dialog.undo), "quote": "", "target": None}
        fragment = None
        if dialog.target:
            a, b = dialog.target.locate(doc)
            state.update(quote=dialog.target.quote, target=doc.address(a, b))
            if a in doc.widgets and doc.widgets[a].end == b:
                state["widget"] = a
            elif state["target"] is None:
                figure = doc.block_at(a)
                if figure.tag == "figure" and 'data-wisp-figure="' in figure.opening:
                    state["figure"] = figure.opening.split('data-wisp-figure="', 1)[1].split('"', 1)[0]
                else:
                    state["fragment"] = True
                    fragment = a, b
        state["view"] = doc.marked(*doc.scope(""), fragment=fragment)
        if entry:
            state["entry"] = entry
        return state

    def conflict(self, dialog, doc, exc):
        dialog.pending = None
        dialog.request = ""
        dialog.target = exc.fresh
        dialog.guards.clear()
        raise ChatError(409, str(exc), **self.state(dialog, doc))

    def handle(self, page, data):
        action = data.get("action")
        if action == "open":
            doc = selection.Document(page.read_bytes().decode())
            addr = data.get("target")
            if not isinstance(addr, dict) or not isinstance(addr.get("revision"), str):
                raise ValueError("Недопустимое выделение.")
            before = doc
            stale = addr["revision"] != doc.revision
            if stale:
                with self.lock:
                    cached = self.views.get((page, addr["revision"]))
                if not cached:
                    raise ChatError(409, "Заметка изменилась. Обновите страницу и выделите фрагмент заново.")
                before = selection.Document(cached[0])
            target = before.select(addr)
            notice = ""
            if stale:
                try:
                    a,b = target.locate(doc)
                    target = doc.span(a,b,target.quote)
                except selection.Conflict as exc:
                    target, notice = exc.fresh, str(exc)
            dialog = Dialog(page, target)
            ident = uuid.uuid4().hex
            with self.lock:
                self.dialogs[ident] = dialog
            result = {"dialog": ident, "view": before.marked(*before.scope(""))}
            if stale:
                result.update(current=self.state(dialog, doc), notice=notice)
            return result
        ident = data.get("dialog")
        with self.lock:
            dialog = self.dialogs.get(ident) if isinstance(ident, str) else None
        if not dialog or dialog.page != page:
            raise ChatError(409, "Диалог закрыт. Выделите фрагмент заново.")
        if action == "close":
            self.close(ident, dialog)
            return {}
        with dialog.lock:
            if dialog.closed:
                raise ChatError(409, "Диалог закрыт.")
            dialog.touched = time.monotonic()
            if action == "confirm":
                rid = data.get("request")
                if isinstance(rid, str) and rid in dialog.confirmed:
                    return dialog.confirmed[rid]
                if not rid or dialog.request != rid or not dialog.pending:
                    raise ChatError(409, "Запрос уже закрыт.")
                return self.apply(dialog, rid)
            if dialog.request:
                raise ChatError(409, "Предыдущий запрос ещё выполняется.")
            if action == "undo":
                return self.revert(dialog)
            command = data.get("command")
            if action != "ask" or not isinstance(command, str) or not command.strip():
                raise ValueError("Введите команду для Codex.")
            if not dialog.target:
                raise ChatError(409, "Выделите фрагмент заново.")
            doc = selection.Document(page.read_bytes().decode())
            try:
                a, b = dialog.target.locate(doc)
                for guard in dialog.guards:
                    guard.locate(doc)
            except selection.Conflict as exc:
                self.conflict(dialog, doc, exc)
            dialog.target = doc.span(a, b, dialog.target.quote)
            rid = uuid.uuid4().hex
            dialog.request = rid
            context = {"command": command, "selection": dialog.target.quote, "selection_html": doc.source[a:b],
                       "history": list(dialog.history),
                       "html": doc.source}
        try:
            result = selection.reply(self.adapter("generate", rid, context))
            with dialog.lock:
                if dialog.closed or dialog.request != rid:
                    raise ChatError(409, "Запрос отменён.")
                dialog.touched = time.monotonic()
                if result["edit"] is None:
                    dialog.history.append({"command": command, "result": result})
                    dialog.request = ""
                    return {"text": result["message"], "canUndo": bool(dialog.undo)}
                dialog.pending = (command, result, doc)
                return {"request": rid}
        except Exception:
            with dialog.lock:
                if dialog.request == rid:
                    dialog.request = ""
            raise

    def apply(self, dialog, rid):
        command, result, initial = dialog.pending
        previous, guards = dialog.target, list(dialog.guards)
        def transform(doc):
            nonlocal change
            try:
                for guard in guards:
                    guard.locate(doc)
                if result["edit"]["after_block"]:
                    # Помимо фразы проверяем конец абзаца и прежнее место вставки.
                    _, old_end = previous.locate(initial)
                    _, new_end = previous.locate(doc)
                    old_block, new_block = initial.block_at(old_end-1), doc.block_at(new_end-1)
                    def boundary(document, block):
                        tail = document.source[block.end:].lstrip()
                        return document.source[block.start:block.end], tail.partition(">")[0]
                    if boundary(initial, old_block) != boundary(doc, new_block):
                        a, b = previous.locate(doc)
                        raise selection.Conflict(doc.span(a,b,previous.quote))
                change = selection.edit(doc, previous, result)
                return change.source
            except selection.Conflict as exc:
                self.conflict(dialog, doc, exc)
        change = None
        doc, entry = self.save(dialog.page, transform)
        dialog.undo.append((change, previous, guards))
        dialog.target = change.target
        if result["edit"]["after_block"]:
            dialog.guards.append(change.inverse)
        dialog.history.append({"command": command, "result": result})
        dialog.request = ""
        dialog.pending = None
        response = self.state(dialog, doc, entry)
        a, b = previous.locate(initial)
        if a in initial.widgets and initial.widgets[a].end == b and not result["edit"]["after_block"]:
            response["replacedWidget"] = True
        response["text"] = result["message"]
        dialog.confirmed[rid] = response
        return response

    def revert(self, dialog):
        if not dialog.undo:
            raise ValueError("В этом диалоге нет правок для отмены.")
        change, previous, guards = dialog.undo[-1]
        restored_target = None
        def transform(doc):
            nonlocal restored_target
            try:
                a, b = change.inverse.locate(doc)
                restored = doc.source[:a] + change.original + doc.source[b:]
                restored_doc = selection.Document(restored)
                if change.original:
                    start = a + change.selection_offset
                    end = start + len(previous.raw)
                else:
                    start, end = previous.locate(doc)
                    if a < end or a != selection.after_block(restored_doc,end):
                        raise selection.Conflict(doc.span(start,end,previous.quote))
                restored_target = restored_doc.span(start,end,previous.quote)
                return restored
            except selection.Conflict as exc:
                self.conflict(dialog, doc, exc)
        doc, entry = self.save(dialog.page, transform)
        dialog.undo.pop()
        dialog.target, dialog.guards = restored_target, guards
        dialog.history.append({"undo": True})
        return self.state(dialog, doc, entry)
