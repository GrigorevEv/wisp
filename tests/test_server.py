import json
import re
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urljoin
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts import wiki_html as wiki
from scripts import selection
from scripts import selection_chat
from tests.wiki_case import WikiCase


class ServerTest(WikiCase):
    @contextmanager
    def chat_server(self, reply):
        requests = []
        class Adapter(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers["Content-Length"])
                data = json.loads(self.rfile.read(size))
                requests.append((self.path, data))
                result = reply(self.path, data)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
            def log_message(self, *args):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), Adapter) as service:
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict("os.environ", WISP_CODEX_URL="http://127.0.0.1:%d" % service.server_port):
                    with self.server() as base:
                        yield base, requests
            finally:
                service.shutdown()
                thread.join()

    def chat(self, base, path, *, origin=None, **data):
        if isinstance(path, Path):
            path = path.relative_to(self.html).as_posix()
        req = Request(base+"/chat/"+quote(path), data=json.dumps(data).encode(),
                      headers={"Content-Type":"application/json", "Origin":origin or base})
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.load(resp)
        except HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()) if exc.headers.get_content_type()=="application/json" else {}

    def address(self, page):
        source = page.read_bytes().decode()
        run = next(r for r in selection.Document(source).runs.values() if any(
            e.tag == "p" and 'class="sub"' in e.opening for e in r.stack))
        word = source[run.start:run.end]
        return dict(start=[run.start,0], end=[run.start,len(word)], quote=word, revision=selection.digest(source))

    def test_chat_http_context_undo_and_repeated_confirmation(self):
        page = self.create("Тема")
        self.cli("index")
        def reply(path, data):
            return dict(action="answer" if data["command"] == "?" else "replace", text=data["command"], diagram=None)
        with self.chat_server(reply) as (base, requests):
            for path in ("index.html", "../"+page.name, "нет/"+page.name):
                self.assertEqual(self.chat(base, path, action="open", target=self.address(page))[0], 404)
            self.assertEqual(self.chat(base, page, origin="http://example.invalid", action="open")[0], 403)
            status, chat = self.chat(base, page, action="open", target=self.address(page))
            self.assertEqual(status, 200)
            def post(action, **args):
                status, data = self.chat(base, page, action=action, dialog=chat["dialog"], **args)
                self.assertEqual(status, 200, data)
                return data
            before = page.read_bytes()
            self.assertEqual(post("ask", command="?")["text"], "?")
            self.assertEqual(page.read_bytes(), before)
            for word in ("Длиннее", "Короче"):
                expected = page.read_bytes().decode()
                rid = post("ask", command=word)["request"]
                self.assertEqual(requests[-1][1]["html"], expected)
                self.assertTrue(requests[-1][1]["history"])
                applied = post("confirm", request=rid)
                self.assertEqual(applied["quote"], word)
                self.assertEqual(post("confirm", request=rid), applied)
            post("ask", command="?")
            self.assertEqual(post("undo")["quote"], "Длиннее")
            self.assertEqual(post("undo")["quote"], "Тема")
            self.assertIn('class="sub">Тема</p>', page.read_text())

    def test_close_during_generation_and_conflict_on_confirm(self):
        page = self.create("Тема")
        self.cli("index")
        started, stopped = threading.Event(), threading.Event()
        def reply(path, data):
            if "/cancel/" in path:
                stopped.set()
                return {}
            if data["command"] == "Жди":
                started.set()
                stopped.wait(5)
            return dict(action="replace", text="Правка", diagram=None)
        with self.chat_server(reply) as (base, requests), ThreadPoolExecutor(1) as pool:
            def open_chat():
                return self.chat(base, page, action="open", target=self.address(page))[1]["dialog"]
            dialog = open_chat()
            pending = pool.submit(self.chat, base, page, action="ask", dialog=dialog, command="Жди")
            self.assertTrue(started.wait(5))
            self.chat(base, page, action="close", dialog=dialog)
            self.assertTrue(stopped.wait(2))
            self.assertEqual(pending.result()[0], 409)
            first, second = open_chat(), open_chat()
            ids = [self.chat(base,page,action="ask",dialog=d,command="Измени")[1]["request"] for d in (first,second)]
            self.assertEqual(self.chat(base,page,action="confirm",dialog=second,request=ids[1])[0], 200)
            status, fresh = self.chat(base,page,action="confirm",dialog=first,request=ids[0])
            self.assertEqual((status, fresh["quote"]), (409, "Правка"))
            self.chat(base,page,action="ask",dialog=first,command="Повтори")
            self.assertEqual(requests[-1][1]["selection"], "Правка")
            self.assertEqual(requests[-1][1]["html"], page.read_bytes().decode())

    def test_expired_request_releases_dialog_and_cancels_generation(self):
        page = self.create("Тема")
        started, cancelled = threading.Event(), threading.Event()
        def adapter(action, rid, data):
            if action == "cancel":
                cancelled.set()
            else:
                started.set()
                cancelled.wait(3)
            return dict(action="replace",text="Поздний ответ",diagram=None)
        chats = selection_chat.Chats(None, adapter, ttl=0)
        dialog = chats.handle(page, {"action":"open","target":self.address(page)})["dialog"]
        before = page.read_bytes()
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(chats.handle, page, dict(action="ask", command="Жди", dialog=dialog))
            self.assertTrue(started.wait(2))
            chats.expire()
            self.assertTrue(cancelled.is_set())
            with self.assertRaises(selection_chat.ChatError):
                pending.result()
        self.assertFalse(chats.dialogs)
        self.assertEqual(page.read_bytes(), before)

    def test_open_selection_from_stale_representation_and_moved_diagram_undo(self):
        page = self.create("Тема")
        self.cli("index")
        diagram = dict(kind="seq", nodes=["Один","Два"], edges=[dict(start=0,end=1,label="Шаг")])
        with self.chat_server(lambda *_: dict(action="append_diagram",text="Схема",diagram=diagram)) as (base,_):
            with urlopen(base+"/"+quote(page.relative_to(self.html).as_posix())) as response:
                self.assertIn(b"wisp-selection",response.read())
            target = self.address(page)
            page.write_text(page.read_text().replace("</section>", "<p>Чужой текст</p></section>"))
            status, opened = self.chat(base,page,action="open",target=target)
            self.assertEqual((status,opened["current"]["quote"]), (200,"Тема"))
            def post(action, **args):
                return self.chat(base,page,action=action,dialog=opened["dialog"],**args)
            status, pending = post("ask",command="Нарисуй диаграмму")
            self.assertEqual(status,200)
            self.assertEqual(post("confirm",request=pending["request"])[0],200)
            source = page.read_text()
            figure = re.search(r"<figure data-wisp-figure=.*?</figure>",source,re.S)[0]
            page.write_text(source.replace(figure,"").replace('<footer class="foot">',figure+'<footer class="foot">'))
            before = [p.read_bytes() for p in (page,self.index)]
            self.assertEqual(post("undo")[0],409)
            self.assertEqual([p.read_bytes() for p in (page,self.index)],before)
    def test_create_empty_note_and_reject_global_collisions(self):
        folder = "Работа/Архив"
        (self.html / folder).mkdir(parents=True)
        other = self.create("Отчёт", "--alias", "Доклад")
        self.cli("index")

        with self.server() as base:
            def create(title, dest=folder, origin=base):
                request = Request(base + "/notes", data=json.dumps({"title": title, "folder": dest}).encode(),
                                  headers={"Origin": origin, "Content-Type": "application/json"})
                try:
                    with urlopen(request, timeout=5) as response:
                        return response.status, json.load(response)
                except HTTPError as exc:
                    exc.close()
                    return exc.code, {}

            for title, dest, origin, status in (
                    ("нет", folder, "http://other.example", 403),
                    ("", folder, base, 400), ("Тема", "", base, 400), ("Тема", "Работа/Нет", base, 404),
                    ("оТЧёТ", folder, base, 409), ("Доклад", folder, base, 409)):
                with self.subTest(title=title, dest=dest):
                    self.assertEqual(create(title, dest, origin)[0], status)
            title = "План <I> & тест"
            with ThreadPoolExecutor() as pool:
                results = list(pool.map(lambda dest: create(title, dest), (folder, "База знаний")))
            self.assertEqual(sorted(status for status, _ in results), [201, 409])
            result = next(data for status, data in results if status == 201)
            path = self.html / result["file"]
            source = path.read_text()
            self.assertIn("<h1>План &lt;I&gt; &amp; тест</h1>", source)
            self.assertNotIn('<section class="card"', source)
            self.assertNotIn('<p class="sub">', source)
            self.assertEqual(self.request(base, "PATCH", other, title)[0], 409)
            entries = wiki.get_json(self.index.read_text(), "wiki-index")
            self.assertEqual([e["file"] for e in entries if e["title"] == title], [result["file"]])
        self.cli("check", "--html-only")

    def test_move_preserves_links_metadata_and_index(self):
        target = self.create("Шина")
        ref = self.create("Обзор")
        tab = "База знаний"
        sibling = tab + "/hardware/Шины #1"
        for folder in (tab + "/hardware/cpu", sibling):
            (self.html / folder).mkdir(parents=True)
        for path, name, href in ((target, "Обзор", ref.name), (ref, "Шина", target.name)):
            link = f'<a class="wl" href="{href}?theme=dark#пример">{name}</a>'
            if path == ref:
                link += f'<a href="/{quote(tab)}/{href}">Шина</a>'
            source = path.read_text().replace("</h1>", "</h1>" + link)
            path.write_text(source.replace("</body>", '<script>const node = {href: "' + name + '"};</script></body>'))
        self.cli("links")
        self.cli("index")
        meta = wiki.get_json(target.read_text(), "wiki-meta")
        stamp = target.stat().st_mtime_ns
        old = target
        with self.server() as base:
            for folder in (tab + "/hardware/cpu", sibling, tab):
                with self.subTest(folder=folder):
                    new = self.html / folder / target.name
                    key = new.relative_to(self.html).as_posix()
                    status, payload = self.request(base, "PATCH", quote(old.relative_to(self.html).as_posix()), folder=folder)
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(payload), {"file": key})
                    self.assertFalse(old.exists())
                    self.assertEqual(new.stat().st_mtime_ns, stamp)
                    source = new.read_text()
                    self.assertEqual(wiki.get_json(source, "wiki-meta"), meta)
                    for path, name, dest in ((new, "Обзор", ref), (ref, "Шина", new)):
                        href = wiki.relative_href(dest, path.parent)
                        self.assertIn(f'href="{href}?theme=dark#пример"', path.read_text())
                        self.assertEqual(wiki.get_json(path.read_text(), "wiki-tips"), {name: href})
                    self.assertIn(f'href="/{quote(key)}"', ref.read_text())
                    home = wiki.relative_href(self.index, new.parent)
                    for attr in ("href", "action"):
                        self.assertIn(f'{attr}="{home}"', source)
                    entries = wiki.get_json(self.index.read_text(), "wiki-index")
                    self.assertEqual([e["file"] for e in entries if e["title"] == "Шина"], [key])
                    self.cli("check", "--html-only")
                    old = new

    def test_migration_keeps_local_images_and_their_addresses(self):
        self.legacy_tree()
        page = self.html / "hardware/one.html"
        image = self.html / "hardware/Рисунок.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        page.write_text(page.read_text().replace("</h1>", '</h1><img src="Рисунок.png">'))
        self.cli("migrate-tree")
        new = self.html / "База знаний/hardware/one.html"
        href = wiki.relative_href(image, new.parent)
        self.assertIn(f'<img src="{href}">', new.read_text())
        with self.server() as base:
            url = urljoin(base + "/" + quote(new.relative_to(self.html).as_posix()), href)
            with urlopen(url, timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), "image/png")
                self.assertEqual(response.read(), image.read_bytes())
        self.cli("check", "--html-only")

    def test_move_errors_and_current_folder_preserve_files(self):
        page = self.create("Шина")
        folder = page.parent / "hardware"
        folder.mkdir()
        (self.html / "Работа").mkdir()
        occupied = folder / page.name
        self.cli("index")
        occupied.write_text("Занято")
        before = [p.read_bytes() for p in (page, self.index, occupied)]
        with self.server() as base:
            for dest, expected in (("База знаний", 200), ("", 400), ("База знаний/hardware", 409),
                                   ("Работа", 400), ("База знаний/missing", 404), ("../", 400), (False, 400)):
                with self.subTest(dest=dest):
                    self.assertEqual(self.request(base, "PATCH", page, folder=dest)[0], expected)
        self.assertEqual([p.read_bytes() for p in (page, self.index, occupied)], before)

    def test_serves_agent_for_existing_tab_index(self):
        self.create("Проверка")
        self.cli("index")
        original = self.index.read_text()
        # Прежний индекс уже содержал меню заметок и сортировку вкладки.
        old = wiki.block(original, "script", "wiki-sidebar")
        previous = original.replace(old[0], '<script id="wiki-sidebar">/* прежний разделитель */</script>')
        self.index.write_text(previous)
        with self.server() as base, urlopen(base + "/") as response:
            self.assertIn("agent-toggle", response.read().decode())
        self.assertEqual(self.index.read_text(), previous)
        self.cli("sync")
        self.assertEqual(self.index.read_text(), original)

    def test_serves_index_and_notes_with_query_strings(self):
        page = self.html / "папка" / self.create("Заметка", "--folder", "папка").name
        self.cli("index")
        before = [p.read_bytes() for p in (page, self.index)]
        note_url = "/" + quote("папка/zametka.html") + "?theme=dark"
        with self.server() as base:
            with urlopen(base + "/?q=test", timeout=5) as response:
                self.assertEqual(response.read(), before[1])
            with urlopen(base + note_url, timeout=5) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                served = response.read()
                self.assertIn(b'/wisp-selection.js', served)
                self.assertIn(b'<!--wisp-text:', served)
            with urlopen(Request(base + note_url, method="HEAD"), timeout=5) as response:
                self.assertEqual(int(response.headers["Content-Length"]), len(served))
                self.assertEqual(response.read(), b"")
            self.assertEqual([p.read_bytes() for p in (page,self.index)], before)
            (self.html / "_draft.html").write_text("Черновик")
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/_draft.html", timeout=5)
            with error.exception as response:
                self.assertEqual(response.code, 404)

    def test_rejected_requests_preserve_the_note_and_index(self):
        page = self.create("Тема")
        self.create("Другая", "--alias", "Занято")
        self.cli("index")
        before = {p: p.read_bytes() for p in self.html.rglob("*.html")}
        with self.server() as base:
            for title in (None, 17, "  ", "Два\nимени", "a" * 256):
                with self.subTest(title=title):
                    self.assertEqual(self.request(base, "PATCH", page, title)[0], 400)
            self.assertEqual(self.request(base, "PATCH", page, "занято")[0], 409)
            for method in ("PATCH", "DELETE"):
                with self.subTest(method=method):
                    self.assertEqual(self.request(base, method, page, origin=False)[0], 403)
                    self.assertEqual(self.request(base, method, "index.html")[0], 404)
                    self.assertEqual(self.request(base, method, "missing.html")[0], 404)
        self.assertEqual({p: p.read_bytes() for p in self.html.rglob("*.html")}, before)

    def test_rename_using_same_filename_updates_parent_and_search(self):
        page = self.create("Еж")
        child = self.create("Потомок")
        for path, fields in ((page, {"md": "Еж.md"}), (child, {"parent": "Еж"})):
            source = path.read_text()
            meta = wiki.get_json(source, "wiki-meta")
            path.write_text(wiki.set_json(source, "wiki-meta", dict(meta, **fields)))
        self.cli("index")
        before = [p.read_bytes() for p in (page, child, self.index)]
        with self.server() as base:
            self.assertEqual(self.request(base, "PATCH", page, " Еж ")[0], 200)
            self.assertEqual([p.read_bytes() for p in (page, child, self.index)], before)
            status, payload = self.request(base, "PATCH", page, " Ёж ")
        self.assertEqual((status, json.loads(payload)), (200, {"file": page.relative_to(self.html).as_posix()}))
        source = page.read_text()
        self.assertIn("<title>Ёж</title>", source)
        self.assertIn("<h1>Ёж</h1>", source)
        meta = wiki.get_json(source, "wiki-meta")
        self.assertEqual(meta["title"], "Ёж")
        self.assertNotIn("md", meta)
        self.assertEqual(wiki.get_json(child.read_text(), "wiki-meta")["parent"], "Ёж")
        entries = wiki.get_json(self.index.read_text(), "wiki-index")
        self.assertEqual({e["file"]: e["title"] for e in entries}, {"База знаний/ezh.html": "Ёж", "База знаний/potomok.html": "Потомок"})
        self.cli("check")

    def test_nested_links_survive_rename_and_delete(self):
        folder = "hardware/Шины #1"
        self.create("Шина", "--folder", folder)
        target = self.html / folder / "shina.html"
        self.assertIn('href="../../index.html"', target.read_text())
        self.assertIn('action="../../index.html"', target.read_text())
        self.assertIn(target.as_uri(), self.cli("file", "Шина"))
        root = self.create("Обзор")
        self.create("Карта", "--folder", "maps")
        neighbor = self.html / "maps/karta.html"
        pending = '<span class="wl planned" data-target="Шина#Пример">Шина</span>'
        link = '/' + quote(folder + "/shina.html") + '?theme=dark#пример'
        self.index.write_text(self.index.read_text().replace('</main>', f"<a href='{link}'>Перейти</a></main>"))
        for ref in (root, neighbor):
            ref.write_text(ref.read_text().replace("</h1>", "</h1>" + pending))
        self.cli("links")
        self.cli("index")
        self.cli("check")
        with self.server() as base:
            old = quote(folder + "/shina.html")
            with urlopen(base + "/" + old, timeout=5) as response:
                source = re.sub(rb'<!--wisp-text:\d+-->|<script src="/wisp-selection\.js"[^>]*></script>',
                                b"", response.read())
                self.assertEqual(source, target.read_bytes())
            self.assertEqual(self.request(base, "PATCH", old, "Index")[0], 409)
            status, payload = self.request(base, "PATCH", old, "Контроллер")
            self.assertEqual((status, json.loads(payload)), (200, {"file": folder + "/kontroller.html"}))
            new = quote(folder + "/kontroller.html")
            self.assertIn(f"href='/{new}?theme=dark#пример'", self.index.read_text())
            self.assertIn(f'href="../{new}#пример"', root.read_text())
            self.assertIn(f'href="../{new}#пример"', neighbor.read_text())
            self.cli("check")
            self.assertEqual(self.request(base, "DELETE", new)[0], 204)
        self.assertIn('data-target="Контроллер#пример"', neighbor.read_text())
        self.assertIn(folder, wiki.get_json(self.index.read_text(), "wiki-folders"))
        self.cli("check")

    def test_delete_refuses_stale_or_unreadable_index(self):
        page = self.create("Тема")
        original = page.read_bytes()
        with self.server() as base:
            for invalid in ([], {"file": page.name}):
                with self.subTest(index=invalid):
                    self.index.write_text(wiki.set_json(self.index.read_text(), "wiki-index", invalid))
                    index_before = self.index.read_bytes()
                    self.assertEqual(self.request(base, "DELETE", page)[0], 409)
                    self.assertEqual(page.read_bytes(), original)
                    self.assertEqual(self.index.read_bytes(), index_before)
            self.cli("index")
            self.assertEqual(self.request(base, "DELETE", page)[0], 204)
        self.assertFalse(page.exists())
        self.assertEqual(wiki.get_json(self.index.read_text(), "wiki-index"), [])
