import asyncio
import json
import os
import re
import subprocess
import tempfile
import unittest
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, quote, urlsplit

from scripts import wiki_html as wiki
from tests.wiki_case import WikiCase


@unittest.skipUnless(wiki.chrome_bin(), "для проверки интерфейса нужен Chrome или Chromium")
class BrowserTest(WikiCase):
    def test_chat_retries_visible_conflict_with_fresh_selection(self):
        import threading
        from tests.test_server import ServerTest
        note = self.create("Тема")
        self.cli("index")
        started, release = threading.Event(), threading.Event()
        def delayed(path, data):
            started.set()
            release.wait(5)
            return dict(action="replace",text="Ответ",diagram=None)
        async def use_chat(base):
            async with self.browser(base+"/"+quote(note.relative_to(self.html).as_posix())) as (_, evaluate):
                await self.until(evaluate, "document.querySelector('#agent-empty')")
                await evaluate("""const p=document.querySelector('p.sub'), r=document.createRange();
                    r.selectNodeContents(p); getSelection().addRange(r);
                    p.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    const field=document.querySelector('#wisp-chat input'); field.value='Измени';
                    field.form.requestSubmit();""")
                self.assertTrue(await asyncio.to_thread(started.wait,3))
                note.write_text(note.read_text().replace('class="sub">Тема<','class="sub">Свежая тема<'))
                release.set()
                await self.until(evaluate, "!document.querySelector('#wisp-retry').hidden")
                self.assertIn("Свежая тема",await evaluate("document.querySelector('#wisp-chat output').textContent"))
                await evaluate("""const originalFetch=window.fetch; let dropped=false;
                    window.fetch=async (url, options) => {
                      const response=await originalFetch(url,options);
                      if (!dropped && JSON.parse(options.body).action==='confirm' && response.ok) {
                        dropped=true; throw new TypeError('Потеря ответа после сохранения');
                      }
                      return response;
                    };""")
                await evaluate("document.querySelector('#wisp-retry').click()")
                await self.until(evaluate, "document.querySelector('#wisp-chat output').textContent.includes('Нет связи')")
                await evaluate("document.querySelector('#wisp-retry').click()")
                await self.until(evaluate, "document.querySelector('p.sub').textContent==='Ответ'")
        with ServerTest.chat_server(self,delayed) as (base,requests):
            asyncio.run(asyncio.wait_for(use_chat(base),timeout=15))
        self.assertEqual([data["selection"] for path,data in requests if "/generate/" in path],
                         ["Тема","Свежая тема"])

    def test_remove_selected_controls_and_undo_working_widget(self):
        from tests.test_server import ServerTest
        note = self.create("Виджеты")
        widget = ('<section><h4></h4><label>Вход: <input value="hello linux"></label>'
                  '<button>Обработать</button><p>Выход: <output>—</output></p></section>')
        note.write_text(note.read_text().replace('</h1>', '</h1>' + widget + widget.replace("hello linux","world")))
        self.cli("index")
        async def exercise(base):
            async with self.browser(base + "/" + quote(note.relative_to(self.html).as_posix())) as (_, ev):
                await self.until(ev, "document.querySelector('#agent-empty')")
                await ev("""const [w,neighbor]=Array.from(document.querySelectorAll('label'), l=>l.parentElement);
                    const click=el=>el.querySelector('button').click();
                    for (const el of [w,neighbor]) el.querySelector('button').onclick=() => {
                      el.querySelector('output').textContent=el.querySelector('input').value.toUpperCase();
                    };
                    click(w);
                    const range=document.createRange(), label=w.querySelector('label'), output=w.querySelector('output');
                    range.setStart(label.firstChild,0); range.setEnd(output.firstChild,output.firstChild.length);
                    getSelection().addRange(range);
                    label.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    const f=document.querySelector('#wisp-chat input'); f.value='Убери этот интерактив';
                    f.form.requestSubmit()""")
                await self.until(ev, "!document.querySelector('#wisp-undo').hidden")
                self.assertFalse(await ev("w.isConnected"))
                self.assertEqual(await ev("document.querySelectorAll('.wrap input').length"), 1)
                self.assertNotIn(widget, note.read_text())
                self.assertTrue(await ev("neighbor.isConnected"))
                await ev("document.querySelector('#wisp-undo').click()")
                await self.until(ev, "!f.disabled && document.querySelector('#wisp-undo').hidden")
                self.assertIn(widget, note.read_text())
                self.assertTrue(await ev("w.isConnected && neighbor.isConnected"))
                await ev("w.querySelector('input').value='again'; click(w); click(neighbor)")
                self.assertEqual(await ev("[w,neighbor].map(el=>el.querySelector('output').textContent)"), ["AGAIN","WORLD"])
        with ServerTest.chat_server(self, lambda *_: dict(action="replace", text="", diagram=None)) as (base, requests):
            asyncio.run(asyncio.wait_for(exercise(base), timeout=20))
        self.assertEqual(requests[0][1]["selection"], widget)

    def test_agent_formats_table_then_refines_and_undoes(self):
        from tests.test_server import ServerTest
        note = self.create("Сравнение")
        note.write_text(note.read_text().replace('class="sub">Сравнение<', 'class="sub">До. Одна память. После.<'))
        self.cli("index")
        table = '<div class="tbl"><table class="tr"><thead><tr><th scope="col">Память</th></tr></thead><tbody><tr><td>Общая</td></tr></tbody></table></div>'
        def reply(path, data):
            markup = table if data["command"] == "Оформи в виде таблицы" else '<ul><li>Общая</li></ul>'
            return dict(message="Готово.", edit=dict(html=markup, after_block=False))
        async def exercise(base):
            async with self.browser(base + "/" + quote(note.relative_to(self.html).as_posix())) as (_, ev):
                await self.until(ev, "document.querySelector('#agent-empty')")
                await ev("""const d=document, p=d.querySelector('p.sub'), r=d.createRange(), n=p.lastChild;
                    r.setStart(n,4); r.setEnd(n,15); getSelection().addRange(r);
                    p.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    const f=d.querySelector('#wisp-chat input'), ask=s=>{f.value=s; f.form.requestSubmit()};
                    ask('Оформи в виде таблицы')""")
                await self.until(ev, "document.querySelector('.wrap table.tr td')?.textContent === 'Общая'")
                self.assertIn(table, note.read_text())
                self.assertNotIn("<table", await ev("d.querySelector('#wisp-chat [role=log]').textContent"))
                self.assertTrue(await ev("CSS.highlights.has('wisp-target') && !f.disabled"))
                await ev("ask('Теперь списком')")
                await self.until(ev, "Array.from(document.querySelectorAll('.wrap li')).some(el=>el.textContent==='Общая')")
                await ev("d.querySelector('#wisp-undo').click()")
                await self.until(ev, "document.querySelector('.wrap table.tr')")
                await ev("d.querySelector('#wisp-undo').click()")
                await self.until(ev, "d.querySelector('p.sub').textContent === 'До. Одна память. После.'")
        with ServerTest.chat_server(self, reply) as (base, requests):
            asyncio.run(asyncio.wait_for(exercise(base), timeout=20))
        self.assertEqual(requests[0][1]["selection"], "Одна память")
        self.assertEqual(requests[1][1]["selection_html"], table)

    def test_delete_selection_and_undo_in_agent_panel(self):
        from tests.test_server import ServerTest

        note = self.create("Пример")
        phrase = "Нажмите для примера"
        note.write_text(note.read_text().replace('class="sub">Пример<', f'class="sub">До. {phrase}. После.<'))
        self.cli("index")

        async def exercise(base):
            path = quote(note.relative_to(self.html).as_posix())
            async with self.browser(base + "/#p=" + path) as (_, ev):
                await self.until(ev, "document.querySelector('#view')?.contentDocument?.readyState==='complete'"
                                     " && document.querySelector('#view').contentDocument.querySelector('p.sub')")
                await ev("""const d=document.querySelector('#view').contentDocument, p=d.querySelector('p.sub');
                    const node=p.lastChild, r=d.createRange();
                    r.setStart(node,4); r.setEnd(node,node.textContent.indexOf(' После.'));
                    d.getSelection().addRange(r);
                    p.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    const f=document.querySelector('#wisp-chat input'); f.value='убери этот интерактив';
                    f.form.requestSubmit();""")
                await self.until(ev, "!document.querySelector('#wisp-undo').hidden")
                self.assertEqual(await ev("p.textContent"), "До.  После.")
                self.assertNotIn(phrase, note.read_text())
                self.assertFalse(await ev("d.defaultView.CSS.highlights.has('wisp-target')"))
                self.assertTrue(await ev("f.disabled"))
                self.assertIn("удалён", await ev("document.querySelector('#wisp-chat [role=log]').textContent"))
                # Поиск уже использует содержимое после удаления.
                await ev("const q=document.querySelector('#q'); q.value='Нажмите'; q.dispatchEvent(new Event('input'))")
                await self.until(ev, "document.querySelector('#list a[data-file]') === null")
                await ev("document.querySelector('#wisp-undo').click()")
                await self.until(ev, "!f.disabled && document.querySelector('#wisp-undo').hidden")
                self.assertEqual(await ev("p.textContent"), f"До. {phrase}. После.")
                self.assertTrue(await ev("d.defaultView.CSS.highlights.has('wisp-target')"))
                await self.until(ev, "document.querySelector('#list a[data-file]')")
                self.assertIn(f"До. {phrase}. После.", note.read_text())
        with ServerTest.chat_server(self, lambda *_: dict(action="replace", text="", diagram=None)) as (base, requests):
            asyncio.run(asyncio.wait_for(exercise(base), timeout=20))
        self.assertEqual(requests[0][1]["selection"], phrase + ".")

    def test_selection_chat_with_mouse_keyboard_and_cancel(self):
        from tests.test_server import ServerTest
        import threading
        note = self.html / "папка" / self.create("Проба", "--folder", "папка").name
        note.write_text(note.read_text().replace('class="sub">Проба', 'class="sub">слово, слово после')
                        .replace("</head>", "<style>p.sub{margin-top:950px}.wrap{min-height:3000px}</style></head>"))
        self.cli("index")
        started, stopped = threading.Event(), threading.Event()
        def reply(path, data):
            if "/cancel/" in path:
                stopped.set()
                return {}
            if data["command"] == "Вопрос":
                return dict(action="answer", text="Пояснение", diagram=None)
            if data["command"] == "Жди":
                started.set()
                stopped.wait(5)
            return dict(action="replace", text=data["command"], diagram=None)
        async def scenario(address, frame, requests):
            async with self.browser(address) as (command, evaluate):
                doc = "document.querySelector('#view').contentDocument" if frame else "document"
                async def js(expr):
                    return await evaluate("((d)=>{" + expr + "})("+doc+")")
                async def wait(expr):
                    for _ in range(150):
                        if await js("return "+expr):
                            return
                        await asyncio.sleep(.02)
                    state = await js("""return [d.activeElement.tagName, d.getSelection().toString(),
                        document.querySelector('#wisp-chat')?.textContent, d.querySelector('p.sub')?.innerHTML,
                        d.defaultView.CSS.highlights.size]""")
                    self.fail(f"{expr}: {state}")
                await wait("d && d.querySelector('script[src*=wisp-selection]') && d.readyState==='complete'"
                           " && !!document.querySelector('#agent-empty')")
                self.assertIn("Выделите текст в заметке", await evaluate("document.querySelector('#agent').innerText"))
                async def select_word(second=True):
                    # Реальные координаты мыши внутри iframe. Для прямого адреса — Shift+стрелки.
                    xy = await js("""const p=d.querySelector('p.sub'), node=p.lastChild;
                        const r=d.createRange(), pos=%d; r.setStart(node,pos); r.setEnd(node,pos+1);
                        p.scrollIntoView({block:'center'}); const box=r.getBoundingClientRect();
                        const f=d.defaultView.frameElement?.getBoundingClientRect();
                        if (!f) { const s=d.getSelection(); s.removeAllRanges(); s.addRange(r); }
                        return [box.x+box.width/2+(f?.x||0),box.y+box.height/2+(f?.y||0)]""" % (7 if second else 0))
                    if frame:
                        for event in ("mousePressed","mouseReleased"):
                            await command("Input.dispatchMouseEvent",type=event,x=xy[0],y=xy[1],button="left",clickCount=2)
                    else:
                        for _ in range(4):
                            await command("Input.dispatchKeyEvent",type="rawKeyDown",key="ArrowRight",code="ArrowRight",
                                          windowsVirtualKeyCode=39,modifiers=8,commands=["MoveRightAndModifySelection"])
                            await command("Input.dispatchKeyEvent",type="keyUp",key="ArrowRight",code="ArrowRight",
                                          windowsVirtualKeyCode=39,modifiers=8)
                            self.assertFalse(await js("return !!document.querySelector('#wisp-chat')"))
                        await command("Input.dispatchKeyEvent",type="keyUp",key="Shift",windowsVirtualKeyCode=16)
                    await wait("document.activeElement.matches('#wisp-chat input')")
                async def send(text):
                    await command("Input.insertText",text=text)
                    await command("Input.dispatchKeyEvent",type="keyDown",key="Enter",windowsVirtualKeyCode=13,text="\r")
                    await command("Input.dispatchKeyEvent",type="keyUp",key="Enter",windowsVirtualKeyCode=13)
                await select_word()
                self.assertTrue(await js("return d.defaultView.CSS.highlights.has('wisp-target')"))
                top = await js("return d.querySelector('p.sub').getBoundingClientRect().top")
                self.assertGreater(await js("return d.defaultView.scrollY"),0)
                await send("Вопрос")
                await wait("document.querySelector('#wisp-chat [role=log]').textContent.includes('Пояснение')")
                self.assertEqual(await js("return d.querySelector('p.sub').textContent"), "слово, слово после")
                count = len(requests)
                for word in ("Развёрнуто", "Кратко"):
                    await send(word)
                    await wait(f"d.querySelector('p.sub').textContent==='слово, {word} после'")
                    self.assertAlmostEqual(await js("return d.querySelector('p.sub').getBoundingClientRect().top"),top,delta=2)
                self.assertEqual(len(requests)-count, 2)
                self.assertEqual(requests[count][1]["selection"], "слово")
                self.assertEqual(requests[-1][1]["selection"], "Развёрнуто")
                if frame:
                    await evaluate("document.querySelector('#q').value='Кратко';document.querySelector('#q').dispatchEvent(new Event('input'))")
                    self.assertTrue(await evaluate("!!document.querySelector('#list a[data-file]')"))
                for word in ("Развёрнуто","слово"):
                    await js("document.querySelector('#wisp-undo').click()")
                    await wait(f"d.querySelector('p.sub').textContent==='слово, {word} после'")
                await js("document.querySelector('#wisp-chat input').focus()")
                started.clear()
                stopped.clear()
                await send("Жди")
                await asyncio.to_thread(started.wait, 3)
                self.assertTrue(started.is_set())
                if frame:
                    await select_word(False)
                    await wait("!document.querySelector('#wisp-chat output').textContent")
                else:
                    await command("Input.dispatchKeyEvent",type="keyDown",key="Escape",windowsVirtualKeyCode=27)
                    await wait("!document.querySelector('#wisp-chat')")
                    self.assertIn("Выделите текст в заметке", await evaluate("document.querySelector('#agent').innerText"))
                self.assertTrue(await asyncio.to_thread(stopped.wait,3))
                self.assertNotIn('class="sub">Жди', note.read_text())
        with ServerTest.chat_server(self,reply) as (base,requests):
            path=quote("папка/"+note.name)
            for frame in (True,False):
                address=base+("/#p="+path if frame else "/"+path)
                asyncio.run(asyncio.wait_for(scenario(address,frame,requests),timeout=40))
        async def offline():
            async with self.browser(note.as_uri()) as (_,evaluate):
                self.assertEqual(await evaluate("""(() => { const r=document.createRange();
                    r.selectNodeContents(document.querySelector('p.sub'));
                    const s=getSelection(); s.removeAllRanges(); s.addRange(r);
                    return [s.toString(),!!document.querySelector('#wisp-chat,script[src*=wisp-selection]')]; })()"""),
                    ["слово, слово после",False])
        asyncio.run(asyncio.wait_for(offline(),timeout=15))

    def test_collapsed_agent_preserves_selection_request_and_undo(self):
        from tests.test_server import ServerTest
        import threading

        note = self.create("Строка")
        other = self.create("Другая")
        self.cli("index")
        started, release, stopped = (threading.Event() for _ in range(3))
        def reply(path, data):
            if "/cancel/" in path:
                stopped.set()
                return {}
            started.set()
            release.wait(8)
            return dict(action="replace", text="Ответ", diagram=None)

        async def exercise(base):
            path = quote(note.relative_to(self.html).as_posix())
            async with self.browser(base + "/#p=" + path) as (cmd, ev):
                await ev("""window.noteDoc = () => document.querySelector('#view').contentDocument;
                    window.selectText = selector => {
                      const d=noteDoc(), el=d.querySelector(selector), r=d.createRange(), s=d.getSelection();
                      d.defaultView.focus(); r.selectNodeContents(el); s.removeAllRanges(); s.addRange(r);
                      el.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    };
                    window.toggleAgent = () => document.querySelector('#agent-toggle').click();
                    window.ask = () => { const f=document.querySelector('#wisp-chat input');
                      f.value='Измени'; f.form.requestSubmit(); };""")
                await ev("toggleAgent(); selectText('p.sub')")
                self.assertEqual(await ev("noteDoc().getSelection().toString()"), "Строка")
                self.assertFalse(await ev("!!document.querySelector('#wisp-chat')"))
                self.assertEqual(await ev("document.activeElement.id"), "view")
                await ev("toggleAgent()")
                self.assertTrue(await ev("document.activeElement.matches('#wisp-chat input')"))
                await ev("ask()")
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                await ev("toggleAgent(); selectText('h1')")
                self.assertEqual(await ev("noteDoc().getSelection().toString()"), "Строка")
                self.assertFalse(stopped.is_set())
                release.set()
                await self.until(ev, "noteDoc().querySelector('p.sub').textContent === 'Ответ'")
                self.assertEqual(await ev("document.activeElement.id"), "view")
                await ev("toggleAgent()")
                self.assertIn("Ответ", await ev("document.querySelector('#wisp-chat [role=log]').innerText"))
                self.assertTrue(await ev("document.querySelector('#wisp-discuss').checkVisibility()"))
                await ev("document.querySelector('#wisp-undo').click()")
                await self.until(ev, "noteDoc().querySelector('p.sub').textContent === 'Строка'")
                started.clear()
                release.clear()
                await ev("ask()")
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                await ev("document.querySelector('#wisp-discuss').click()")
                self.assertTrue(await asyncio.to_thread(stopped.wait, 3))
                self.assertEqual(await ev("document.querySelector('#wisp-chat [role=log]').textContent"), "")
                self.assertTrue(await ev("document.querySelector('#wisp-undo').hidden"))
                release.set()
                await ev("ask()")
                await self.until(ev, "noteDoc().querySelector('h1').textContent === 'Ответ'")
                self.assertEqual(await ev("noteDoc().querySelector('p.sub').textContent"), "Строка")
                before = [p.read_bytes() for p in (note, other)]
                # Завершение диалога из поля ввода сохраняет предыдущую правку.
                for finish in ("escape", "open", "collapsed"):
                    started.clear()
                    release.clear()
                    stopped.clear()
                    await ev("selectText('p.sub'); ask()")
                    self.assertTrue(await asyncio.to_thread(started.wait, 3))
                    if finish == "escape":
                        await cmd("Input.dispatchKeyEvent", type="keyDown", key="Escape", windowsVirtualKeyCode=27)
                    else:
                        if finish == "collapsed":
                            await ev("toggleAgent()")
                        await ev("document.querySelector('#list a[data-file$=\"/drugaya.html\"]').click()")
                    self.assertTrue(await asyncio.to_thread(stopped.wait, 3))
                    release.set()
                    await self.until(ev, "!document.querySelector('#wisp-chat')")
                    self.assertEqual([p.read_bytes() for p in (note, other)], before)
                    if finish != "escape":
                        await self.until(ev, "noteDoc()?.querySelector('h1')?.textContent === 'Другая'")
                        if finish == "collapsed":
                            await ev("toggleAgent()")
                        await ev("selectText('p.sub')")
                        self.assertTrue(await ev("document.querySelector('#wisp-chat input') === document.activeElement"))
                        await ev("document.querySelector('#list a[data-file$=\"/stroka.html\"]').click()")
                        await self.until(ev, "noteDoc()?.querySelector('h1')?.textContent === 'Ответ'")
        with ServerTest.chat_server(self, reply) as (base, _):
            asyncio.run(asyncio.wait_for(exercise(base), timeout=40))

    def test_narrow_panels_keep_reading_position_and_desktop_settings(self):
        note = self.create("Проба")
        note.write_text(note.read_text().replace("</head>", "<style>p.sub{margin-top:950px}.wrap{min-height:3000px}</style></head>"))
        self.create("Обзор")
        self.cli("index")
        path = quote(note.relative_to(self.html).as_posix())

        async def exercise(base, frame):
            address = base + ("/#p=" if frame else "/") + path
            async with self.browser(address) as (cmd, ev):
                async def resize(width):
                    await cmd("Emulation.setDeviceMetricsOverride", width=width, height=700, deviceScaleFactor=1, mobile=False)
                await resize(390)
                await cmd("Page.reload")
                await self.until(ev, "document.querySelector('#agent-toggle')?.ariaExpanded === 'false'")
                doc = "document.querySelector('#view').contentDocument" if frame else "document"
                await self.until(ev, f"{doc}?.querySelector('p.sub')")
                await ev(f"window.d={doc}; d.querySelector('p.sub').scrollIntoView({{block:'center'}})")
                y = await ev("d.defaultView.scrollY")
                self.assertGreater(y, 0)
                await ev("""const p=d.querySelector('p.sub'), r=d.createRange(); r.selectNodeContents(p);
                    d.getSelection().removeAllRanges(); d.getSelection().addRange(r);
                    p.dispatchEvent(new KeyboardEvent('keyup',{key:'Shift',bubbles:true}));
                    document.querySelector('#agent-toggle').click()""")
                self.assertTrue(await ev("document.activeElement.matches('#wisp-chat input')"))
                self.assertEqual(await ev("document.querySelector('#agent').offsetWidth"), 390)
                await ev("document.querySelector('#agent-toggle').click()")
                self.assertEqual(await ev("d.defaultView.scrollY"), y)
                await ev("document.querySelector('#toggle').click()")
                listing = "document" if frame else "document.querySelector('#wisp-note-list').contentDocument"
                await self.until(ev, f"{listing}?.querySelector('#list a')")
                self.assertEqual(await ev(f"{listing}.querySelector('#side').offsetWidth"), 390)
                await ev(f"{listing}.querySelector('#toggle').click()")
                self.assertEqual(await ev("d.defaultView.scrollY"), y)
                await resize(1200)
                await self.until(ev, "document.querySelector('#agent-toggle').ariaExpanded === 'true'")
                self.assertTrue(await ev("document.querySelector('#wisp-chat input').checkVisibility()"))
                if frame:
                    self.assertEqual(await ev("document.querySelector('#toggle').ariaExpanded"), "true")
                await resize(390)
                await self.until(ev, "document.querySelector('#agent-toggle').ariaExpanded === 'false'")
                await ev("document.querySelector('#toggle').click()")
                await ev(f"{listing}.querySelector('#list a[data-file$=\"/obzor.html\"]').click()")
                await self.until(ev, f"{doc}?.querySelector('h1')?.textContent === 'Обзор'")
                await self.until(ev, "document.querySelector('#agent-toggle')?.ariaExpanded === 'false'")
                self.assertFalse(await ev("!!document.querySelector('#wisp-chat')"))
        with self.server() as base:
            for frame in (True, False):
                asyncio.run(asyncio.wait_for(exercise(base, frame), timeout=30))

    def index_dom(self, query, *, profile=None, base=None):
        with tempfile.TemporaryDirectory() as fresh_profile:
            result = subprocess.run([wiki.chrome_bin(), "--headless=new", "--disable-gpu",
                                     "--disable-background-networking", "--user-data-dir=" + str(profile or fresh_profile),
                                     "--virtual-time-budget=1500", "--dump-dom", (base or self.index.as_uri()) + query],
                                    capture_output=True, text=True, timeout=30, check=True)
        self.assertIn('data-ready="1"', result.stdout)
        return result.stdout

    def sidebar(self, query):
        dom = self.index_dom(query)
        match = re.search(r"<aside\b[^>]*>(.*?)</aside>", dom, re.S)
        self.assertIsNotNone(match)
        return match[1]

    def test_sidebar_width_survives_collapse_and_reload(self):
        observe = """<script>
const side = document.getElementById("side"), toggle = document.getElementById("toggle");
const divider = side.querySelector('[role="separator"][aria-orientation="vertical"]');
if (divider) {
  const widths = [side.offsetWidth];
  if (!localStorage.getItem("test-adjusted")) {
    localStorage.setItem("test-adjusted", "1");
    divider.focus();
    document.activeElement.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowRight", bubbles: true}));
    widths.push(side.offsetWidth);
    toggle.click();
    widths.push(side.offsetWidth, divider.getClientRects().length);
    toggle.click();
    widths.push(side.offsetWidth);
  }
  document.body.dataset.widths = widths.join(",");
}
</script>"""
        self.index.write_text(self.index.read_text().replace("</body>", observe + "</body>"))
        profile = self.root / "профиль"
        first = self.index_dom("", profile=profile)
        widths = re.search(r'data-widths="([0-9,]+)"', first)
        self.assertIsNotNone(widths, "нет вертикального разделителя списка")
        initial, adjusted, collapsed, visible_dividers, reopened = map(int, widths[1].split(","))
        self.assertEqual(initial, 320)
        self.assertGreater(adjusted, initial)
        self.assertEqual((collapsed, visible_dividers, reopened), (46, 0, adjusted))
        self.assertIn(f'data-widths="{adjusted}"', self.index_dom("", profile=profile))

    def test_agent_and_list_resize_collapse_and_reload(self):
        note = self.create("Проверка")
        self.cli("index")

        async def exercise(base):
            async with self.browser(base + "/#p=" + quote(note.relative_to(self.html).as_posix())) as (cmd, ev):
                await ev("window.widths = () => ['side','view','agent'].map(id => document.getElementById(id).offsetWidth)")
                side, reading, agent = await ev("widths()")
                self.assertEqual(side, 320)
                self.assertGreaterEqual(min(reading, agent), 240)
                await ev("document.querySelector('#agent [role=separator]').dispatchEvent("
                         "new KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}))")
                self.assertEqual(await ev("widths()"), [side, reading-16, agent+16])
                await ev("document.querySelector('#side [role=separator]').dispatchEvent("
                         "new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}))")
                self.assertEqual(await ev("widths()"), [side+16, reading-32, agent+16])
                x = await ev("document.querySelector('#agent').getBoundingClientRect().left")
                await cmd("Input.dispatchMouseEvent", type="mousePressed", x=x, y=150, button="left", buttons=1)
                await cmd("Input.dispatchMouseEvent", type="mouseMoved", x=x-70, y=150, button="left", buttons=1)
                await cmd("Input.dispatchMouseEvent", type="mouseReleased", x=x-70, y=150, button="left")
                expected = await ev("widths()")
                self.assertEqual(expected, [side+16, reading-102, agent+86])
                await ev("document.querySelector('#agent-toggle').click()")
                self.assertEqual(await ev("widths()[0]"), expected[0])
                self.assertGreater(await ev("widths()[1]"), expected[1])
                await ev("document.querySelector('#toggle').click()")
                self.assertEqual(await ev("document.querySelector('#agent-toggle').ariaExpanded"), "false")
                await cmd("Page.reload")
                await self.until(ev, "document.querySelector('#toggle')?.ariaExpanded === 'false'"
                                     " && document.querySelector('#agent-toggle')?.ariaExpanded === 'false'")
                await ev("document.querySelector('#toggle').click(); document.querySelector('#agent-toggle').click()")
                self.assertEqual(await ev("['side','view','agent'].map(id=>document.getElementById(id).offsetWidth)"), expected)
                for width in (800, 1200):
                    await cmd("Emulation.setDeviceMetricsOverride", width=width, height=800, deviceScaleFactor=1, mobile=False)
                    await self.until(ev, f"document.querySelector('#view').offsetWidth === {320 if width == 800 else expected[1]}")
                self.assertEqual(await ev("['side','view','agent'].map(id=>document.getElementById(id).offsetWidth)"), expected)
                await ev("localStorage.setItem('wiki-side-width','410');localStorage.setItem('wiki-side','collapsed')")
                await cmd("Page.reload")
                await self.until(ev, "document.querySelector('#toggle')?.ariaExpanded === 'false'"
                                     " && document.querySelector('#agent-toggle')?.ariaExpanded === 'true'")
                await ev("document.querySelector('#toggle').click()")
                self.assertEqual(await ev("document.querySelector('#side').offsetWidth"), 410)
        with self.server() as base:
            asyncio.run(asyncio.wait_for(exercise(base), timeout=30))

    async def until(self, evaluate, condition):
        for _ in range(150):
            if await evaluate(f"Boolean({condition})"):
                return
            await asyncio.sleep(.02)
        self.fail(condition)

    @asynccontextmanager
    async def browser(self, address):
        # Chrome принимает команды DevTools через дескриптор 3 и отвечает через 4.
        chrome = await asyncio.create_subprocess_exec(
            "sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "chrome",
            wiki.chrome_bin(), "--headless=new", "--disable-gpu", "--remote-debugging-pipe",
            "--user-data-dir=" + str(self.root / "chrome"), "--window-size=1200,800",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, limit=16*1024*1024)
        session = None

        async def command(method, **params):
            request = {"id": 1, "method": method, "params": params}
            if session:
                request["sessionId"] = session
            chrome.stdin.write(json.dumps(request).encode() + b"\0")
            await chrome.stdin.drain()
            while True:
                packet = await chrome.stdout.readuntil(b"\0")
                reply = json.loads(packet[:-1])
                if "id" in reply:
                    self.assertNotIn("error", reply)
                    return reply["result"]

        async def evaluate(expression):
            result = await command("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
            self.assertNotIn("exceptionDetails", result)
            return result["result"].get("value")

        try:
            target = await command("Target.createTarget", url="about:blank")
            attached = await command("Target.attachToTarget", targetId=target["targetId"], flatten=True)
            session = attached["sessionId"]
            await command("Page.navigate", url=address)
            await evaluate('document.readyState === "complete" || new Promise(r => window.addEventListener("load", () => r(true)))')
            yield command, evaluate
        finally:
            chrome.terminate()
            await chrome.wait()

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_drag_sidebar_over_an_open_note(self):
        note = self.create("Проверка")
        self.cli("index")

        async def drag_over_note():
            async with self.browser(self.index.as_uri() + "#p=" + quote(quote(note.relative_to(self.html).as_posix()))) as (command, evaluate):
                width = 'document.getElementById("side").offsetWidth'
                start = await evaluate(width)
                self.assertEqual(await evaluate(f"document.elementFromPoint({start + 180}, 150).tagName"), "IFRAME")
                await command("Input.dispatchMouseEvent", type="mousePressed", x=start, y=150, button="left", buttons=1)
                for delta in (180, -40):
                    await command("Input.dispatchMouseEvent", type="mouseMoved", x=start + delta, y=150, button="left", buttons=1)
                    self.assertEqual(await evaluate(width), start + delta)
                await command("Input.dispatchMouseEvent", type="mouseReleased", x=start - 40, y=150, button="left", buttons=0)
                await command("Input.dispatchMouseEvent", type="mouseMoved", x=start + 180, y=150)
                self.assertEqual(await evaluate(width), start - 40)
                self.assertEqual(await evaluate(f"document.elementFromPoint({start + 180}, 150).tagName"), "IFRAME")
        asyncio.run(asyncio.wait_for(drag_over_note(), timeout=30))

    async def wait_for_file(self, evaluate, file):
        selector = json.dumps('#list a[data-file="' + file + '"]')
        for _ in range(100):
            if await evaluate(f"document.readyState === 'complete' && document.querySelectorAll({selector}).length === 1"):
                self.assertTrue((self.html / file).is_file())
                return
            await asyncio.sleep(.05)
        state = await evaluate("""[location.hash, document.activeElement.outerHTML.slice(0, 200),
            document.body.dataset.error, Array.from(document.querySelectorAll('#list a[data-file]'), a => a.dataset.file)]""")
        self.fail(f"В списке не появилась заметка {file}: {state}")

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_move_from_search_menu_keeps_open_heading(self):
        note = self.create("Шина")
        folder = "База знаний/hardware/Шины #1"
        destination = self.html / folder / note.name
        destination.parent.mkdir(parents=True)
        (self.html / "Работа/hardware").mkdir(parents=True)
        self.cli("index")
        anchor = quote("пример")
        query = "#q=" + quote("Шина") + "&p=" + quote(quote(note.relative_to(self.html).as_posix()) + "#" + anchor)

        async def use_menu(base):
            async with self.browser(base + "/" + query) as (command, evaluate):
                async def folders():
                    await evaluate("""document.querySelector('#list a[data-file]').dispatchEvent(
                        new MouseEvent('contextmenu', {bubbles:true})); document.querySelector('#menu-move').click()""")
                    return await evaluate("Array.from(document.querySelectorAll('#move-folders button'), b => b.textContent)")

                self.assertEqual(await folders(), ["База знаний", "База знаний/hardware", folder])
                self.assertTrue(await evaluate("document.querySelector('#move-folders button').disabled"))
                await command("Input.dispatchKeyEvent", type="keyDown", key="Escape", windowsVirtualKeyCode=27)
                await command("Input.dispatchKeyEvent", type="keyUp", key="Escape", windowsVirtualKeyCode=27)
                self.assertFalse(await evaluate("document.querySelector('#note-menu').matches(':popover-open')"))
                await folders()
                dest_button = "document.querySelector('#move-folders button:last-child')"
                destination.write_bytes(note.read_bytes())
                await evaluate("window.alert = msg => document.body.dataset.error = msg")
                await evaluate(dest_button + ".click()")
                error = await evaluate("""new Promise(resolve => {
                    function check() { document.body.dataset.error ? resolve(document.body.dataset.error) : setTimeout(check, 20); }
                    check();
                })""")
                self.assertIn("уже есть", error)
                destination.unlink()
                await folders()
                await evaluate(dest_button + ".focus()")
                await command("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", text="\r", windowsVirtualKeyCode=13)
                await command("Input.dispatchKeyEvent", type="keyUp", key="Enter", windowsVirtualKeyCode=13)
                moved = folder + "/" + note.name
                await self.wait_for_file(evaluate, moved)
                self.assertFalse(note.exists())
                self.assertEqual(await evaluate("document.querySelector('#q').value"), "Шина")
                expected = quote(moved) + "#" + anchor
                self.assertEqual(await evaluate("new URLSearchParams(location.hash.slice(1)).get('p')"), expected)
                self.assertEqual(await evaluate("document.querySelector('#view').contentWindow.location.href"), base + "/" + expected)
                await folders()
                await evaluate("document.querySelector('#move-folders button').click()")
                await self.wait_for_file(evaluate, note.relative_to(self.html).as_posix())
                self.assertFalse(destination.exists())
        with self.server() as base:
            asyncio.run(asyncio.wait_for(use_menu(base), timeout=30))
        self.cli("check", "--html-only")

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_drag_note_to_closed_empty_and_nested_folders(self):
        note = self.create("Шина")
        (self.html / "Работа").mkdir()
        (note.parent / "hardware").mkdir()
        (note.parent / "parts/cpu").mkdir(parents=True)
        self.cli("index")

        async def drag(base):
            async with self.browser(base + "/") as (command, evaluate):
                async def drop(selector, source="#list a[data-file]"):
                    async def center(css):
                        return await evaluate("""(() => {
                            const rect = document.querySelector(%s).getBoundingClientRect();
                            return [rect.x + rect.width / 2, rect.y + rect.height / 2];
                        })()""" % json.dumps(css))
                    x, y = await center(source)
                    dest_x, dest_y = await center(selector)
                    await command("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1)
                    for step in range(1, 11):
                        await command("Input.dispatchMouseEvent", type="mouseMoved", x=x + (dest_x - x) * step / 10,
                                      y=y + (dest_y - y) * step / 10, button="left", buttons=1)
                    await command("Input.dispatchMouseEvent", type="mouseMoved", x=dest_x, y=dest_y, button="left", buttons=1)
                    highlighted = await evaluate("!!document.querySelector('.drop-folder')")
                    await command("Input.dispatchMouseEvent", type="mouseReleased", x=dest_x, y=dest_y, button="left")
                    return highlighted

                self.assertFalse(await drop('button[data-tab="Работа"]'))
                self.assertFalse(await drop("#stats"))
                self.assertTrue(note.exists())
                self.assertTrue(await drop('details[data-folder="База знаний/hardware"]:not([open]) > summary', "#recent a[data-file]"))
                await self.wait_for_file(evaluate, "База знаний/hardware/" + note.name)
                self.assertFalse(note.exists())
                await evaluate("""document.querySelector('[data-folder="База знаний/hardware"] > summary').click();
                    document.querySelector('[data-folder="База знаний/parts"] > summary').click()""")
                self.assertTrue(await drop('[data-folder="База знаний/parts/cpu"] > summary'))
                await self.wait_for_file(evaluate, "База знаний/parts/cpu/" + note.name)
                self.assertFalse((note.parent / "hardware" / note.name).exists())
                await evaluate("document.querySelector('#list a[data-file]').click()")
                self.assertEqual(await evaluate("document.title"), "Шина — База знаний")
                self.assertTrue(await drop('button[data-tab="База знаний"]'))
                await self.wait_for_file(evaluate, note.relative_to(self.html).as_posix())
        with self.server() as base:
            asyncio.run(asyncio.wait_for(drag(base), timeout=30))
        self.cli("check", "--html-only")

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_rename_and_delete_nested_note_from_search(self):
        folder = "Проекты/Архив"
        page = self.create("План", "--folder", folder, "--tag", "задача")
        self.create("Занято", section="Работа")
        self.cli("index")
        async def change(base):
            address = quote(page.relative_to(self.html).as_posix()) + "#" + quote("пример")
            async with self.browser(base + "/#q=" + quote("задача") + "&p=" + quote(address)) as (_, ev):
                menu = """document.querySelector('#list a[data-file]').dispatchEvent(
                    new MouseEvent('contextmenu', {bubbles:true}));"""
                await ev(menu + """const answers=['Занято','Итог']; window.prompt = () => answers.shift() ?? null;
                    document.querySelector('#menu-rename').click()""")
                renamed = folder + "/itog.html"
                await self.wait_for_file(ev, renamed)
                self.assertFalse(page.exists())
                self.assertEqual(await ev("new URLSearchParams(location.hash.slice(1)).get('p')"),
                                 quote(renamed) + "#" + quote("пример"))
                await ev(menu + """window.confirm = message => { document.body.dataset.question=message; return false; };
                    document.querySelector('#menu-delete').click()""")
                self.assertIn("Итог", await ev("document.body.dataset.question"))
                self.assertTrue((self.html / renamed).exists())
                await ev(menu + "window.confirm = () => true; document.querySelector('#menu-delete').click()")
                for _ in range(100):
                    if await ev("document.body.dataset.ready && !document.querySelector('#list a[data-file]')"):
                        break
                    await asyncio.sleep(.05)
                self.assertFalse((self.html / renamed).exists())
                self.assertEqual(await ev("document.querySelector('#stats').textContent"), "Найдено: 0")
        with self.server() as base:
            asyncio.run(asyncio.wait_for(change(base), timeout=30))
        self.cli("check", "--html-only")

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_create_opens_empty_note_at_root_and_in_section(self):
        (self.html / "Работа/Архив/Май").mkdir(parents=True)
        self.create("Занято", "--alias", "Занято (2)")
        self.cli("index")
        # Существующая главная получит команды при первом открытии сервера.
        self.index.write_text(self.index.read_text().replace('id="menu-create-note"', 'id="old-action"'))
        before = self.index.read_bytes()

        async def create(base):
            async with self.browser(base + "/#t=" + quote("Работа")) as (_, ev):
                await ev("""window.prompt = (message, suggested) => {
                      if (!suggested) return 'Занято';
                      document.body.dataset.cancelled = suggested;
                      return null;
                    }; document.querySelector('#create-note').click()""")
                for _ in range(100):
                    if await ev("document.body.dataset.cancelled"):
                        break
                    await asyncio.sleep(.02)
                self.assertEqual(await ev("document.body.dataset.cancelled"), "Занято (3)")
                self.assertEqual(self.index.read_bytes(), before)
                await ev("""window.prompt = (message, suggested) => suggested === 'Занято (3)' ? 'Первая' :
                      message === 'Название заметки' ? 'Занято' : null;
                    document.querySelector('#create-note').click()""")
                await self.wait_for_file(ev, "Работа/pervaya.html")
                self.assertEqual(await ev("document.title"), "Первая — База знаний")
                await ev("""document.querySelector('details[data-folder="Работа/Архив"]').open=true;
                    document.querySelector('details[data-folder="Работа/Архив/Май"] > summary').dispatchEvent(
                      new MouseEvent('contextmenu', {bubbles:true}));
                    window.prompt = () => 'Вторая'; document.querySelector('#menu-create-note').click()""")
                await self.wait_for_file(ev, "Работа/Архив/Май/vtoraya.html")
                self.assertEqual(await ev("document.querySelectorAll('#list details[open]').length"), 2)
                self.assertEqual(await ev("document.querySelector('#list a.on').textContent"), "Вторая")
                self.assertEqual(await ev("document.title"), "Вторая — База знаний")
                self.assertEqual(await ev("document.querySelector('#view').contentDocument.querySelector('h1').textContent"),
                                 "Вторая")
        with self.server() as base:
            asyncio.run(asyncio.wait_for(create(base), timeout=30))
        self.cli("check", "--html-only")

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_search_opens_the_selected_section_and_restores_a_heading(self):
        tab = "Работа & архив"
        other = "Проекты"
        key = tab + "/Архив/plan.html"
        self.create("План", "--folder", tab + "/Архив", "--heading", "Итоги", section="Железо")
        (self.html / other / "Архив").mkdir(parents=True)
        self.cli("index")

        async def verify(home):
            async with self.browser(home) as (cmd, ev):
                async def search(query):
                    await ev("q.value = " + json.dumps(query) + "; q.dispatchEvent(new Event('input'))")
                    await ev("new Promise(resolve => setTimeout(resolve, 120))")
                for name in (other, tab):
                    await search("Архив")
                    folder = name + "/Архив"
                    selector = json.dumps('button[data-folder="' + folder + '"]')
                    await ev("document.querySelector(" + selector + ").click()")
                    self.assertEqual(await ev("document.querySelector('#tabs .on').textContent"), name)
                    self.assertEqual(await ev("document.querySelector('details[open]').dataset.folder"), folder)
                await search("Железо")
                self.assertEqual(await ev("document.querySelector('#list a').dataset.file"), key)
                await search("Итоги")
                await ev("document.querySelector('.ix-hd a').click()")
                saved = await ev("location.href")
                params = parse_qs(urlsplit(saved).fragment)
                self.assertEqual(params["t"], [tab])
                self.assertEqual(params["p"], [quote(key) + "#" + quote("итоги")])
                await cmd("Page.reload")
                for _ in range(100):
                    if await ev("document.readyState === 'complete' && document.title === 'План — База знаний'"):
                        break
                    await asyncio.sleep(.02)
                self.assertEqual(await ev("document.querySelector('#tabs .on').textContent"), tab)
                self.assertEqual(await ev("document.title"), "План — База знаний")
                self.assertEqual(await ev("location.href"), saved)
        with self.server() as base:
            for home in (self.index.as_uri(), base + "/"):
                asyncio.run(asyncio.wait_for(verify(home), timeout=30))

    def test_known_and_stale_bookmarks(self):
        self.create("Тема")
        self.cli("index")
        for bookmark, visible in (("База%20знаний/tema.html%23пример", True), ("removed.html", False)):
            with self.subTest(bookmark=bookmark):
                dom = self.index_dom("#p=" + bookmark)
                frame = re.search(r'<iframe\b[^>]*\bid="view"[^>]*>', dom)
                self.assertIsNotNone(frame)
                self.assertEqual("hidden" not in frame[0], visible)

    def test_search_ranks_title_alias_and_heading_and_requires_all_words(self):
        self.create("Ёж в лесу")
        self.create("Атлас", "--alias", "Ёж в лесу")
        self.create("Карты", "--heading", "Ёж в лесу")
        self.create("Ёж")
        self.create("Встреча", "--tag", "Ёж", "--tag", "лес", section="Встречи")
        self.cli("index")
        result = self.sidebar("?q=" + quote("ЕЖ лес"))
        self.assertEqual(re.findall(r'data-file="([^"]+)"', result), ["База знаний/ezh-v-lesu.html", "База знаний/atlas.html",
                                                                    "База знаний/karty.html", "Встречи/vstrecha.html"])
        self.assertIn("Найдено: 4", result)
        self.assertIn("<mark>Ёж</mark>", result)
        self.assertIn('href="%s#%s"' % (quote("База знаний/karty.html"), quote("ёж-в-лесу")), result)

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_manage_tabs_and_sections_from_empty_index(self):
        # Уже созданная главная получит новые команды при первом открытии через сервер.
        source = self.index.read_text()
        for ident in ("directory-actions", "directory-menu"):
            source = re.sub(r'<div id="' + ident + r'"[^>]*>.*?</div>', "", source, count=1, flags=re.S)
        self.index.write_text(source)

        async def exercise(base):
            async with self.browser(base + "/") as (_, evaluate):
                async def click(selector):
                    await evaluate(f"document.querySelector({json.dumps(selector)}).click()")

                async def wait_for(condition):
                    for _ in range(180):
                        if await evaluate("document.body?.dataset.ready === '1' && (" + condition + ")"):
                            return
                        await asyncio.sleep(.03)
                    self.fail(condition)

                await evaluate("window.prompt = () => 'Работа'")
                await click("#create-tab")
                await wait_for("document.querySelector('#tabs .on')?.textContent === 'Работа'")
                await evaluate("window.prompt = () => 'Архив'")
                await click("#create-section")
                await wait_for("document.querySelector('details[open]')?.dataset.folder === 'Работа/Архив'")
                await evaluate("""window.prompt = (question, suggested) => {
                    if (question.includes('занято')) { document.body.dataset.suggested = suggested; return null; }
                    return 'Архив';
                }""")
                await click("#create-section")
                await wait_for("document.body.dataset.suggested === 'Архив 2'")
                await click("summary button")
                await evaluate("window.prompt = () => 'Зима'")
                await click("#directory-create")
                await wait_for("document.querySelector('details[open] details[open]')?.dataset.folder === 'Работа/Архив/Зима'")
                await click("#tab-menu")
                await evaluate("""var sort = document.querySelector('#tree-sort');
                    sort.value = 'title'; sort.dispatchEvent(new Event('change'));""")
                await evaluate("window.prompt = () => 'Моя вкладка'")
                await click("#directory-rename")
                await wait_for("document.querySelector('#tabs .on')?.textContent === 'Моя вкладка'")
                self.assertEqual(await evaluate("document.querySelector('#tree-sort').value"), "title")
                self.assertIsNone(await evaluate("localStorage.getItem('wiki-sort:Работа')"))
                await click("#tab-menu")
                await evaluate("window.confirm = () => true; window.alert = m => document.body.dataset.error = m")
                await click("#directory-delete")
                await wait_for("document.body.dataset.error?.includes('переместите или удалите')")
                await click("summary button")
                await evaluate("window.prompt = () => 'Весна'")
                await click("#directory-rename")
                await wait_for("document.querySelector('details[open]')?.dataset.folder === 'Моя вкладка/Весна'")
                for selector, name in (("details details summary button", "Зима"), ("summary button", "Весна"),
                                       ("#tab-menu", "Моя вкладка")):
                    await click(selector)
                    await evaluate("window.confirm = m => { document.body.dataset.confirm = m; return false }")
                    await click("#directory-delete")
                    self.assertIn(name, await evaluate("document.body.dataset.confirm"))
                    await click(selector)
                    await evaluate("window.confirm = () => true")
                    await click("#directory-delete")
                    await wait_for(f"!Array.from(document.querySelectorAll('#tabs [data-tab],details[data-folder]'))"
                                   f".some(e => (e.dataset.tab || e.dataset.folder).split('/').pop() === {json.dumps(name)})")
                self.assertTrue(await evaluate("document.querySelector('#create-tab').checkVisibility()"))
                self.assertIsNone(await evaluate("localStorage.getItem('wiki-sort:Моя вкладка')"))
        with self.server() as base:
            asyncio.run(asyncio.wait_for(exercise(base), timeout=45))
        self.assertEqual(wiki.get_json(self.index.read_text(), "wiki-folders"), [])

    def test_tabs_follow_directories_including_empty_tabs(self):
        self.assertNotIn("data-tab=", self.sidebar(""))
        self.legacy_tree()
        old = '<button data-tab="all">Старая кнопка</button>'
        self.index.write_text(self.index.read_text().replace("</nav>", old + "</nav>", 1).replace(
            '<li id="wiki-tree-help">', '<li>Вкладки над списком: прежняя подсказка. '))
        self.cli("migrate-tree")
        self.assertNotIn("Старая кнопка", self.sidebar(""))
        self.assertIn("Каталоги в html/ задают вкладки", self.index.read_text())
        note = self.create("План", "--folder", "Проекты/Архив", section="Работа")
        empty = self.html / "Идеи"
        empty.mkdir()
        self.cli("index")
        with self.server() as base:
            for home in (None, base + "/"):
                dom = self.index_dom("#t=" + quote("Идеи"), base=home)
                self.assertIn('data-tab="Идеи"', dom)
                self.assertIn("Во вкладке пока нет заметок.", dom)
        key = note.relative_to(self.html).as_posix()
        projects = self.sidebar("#t=" + quote("Проекты"))
        self.assertIn('data-folder="Проекты/Архив"', projects)
        self.assertEqual(projects.count(f'data-file="{key}"'), 1)
        self.assertNotIn(key, self.sidebar("#t=" + quote("Работа")))
        empty.rmdir()
        self.cli("index")
        self.assertNotIn('data-tab="Идеи"', self.sidebar("#t=" + quote("Идеи")))

    @unittest.skipUnless(os.name == "posix", "для канала ввода Chrome нужна POSIX-оболочка")
    def test_tab_tree_sorting_and_persistence(self):
        tab = "Встречи"
        for title, folder in (("Апрель", tab), ("Январь", tab),
                              ("Итог", tab + "/Акты"), ("Архив", tab + "/Ящики/Акты"),
                              ("Обзор", tab + "/Ящики/Ядро/Глубже"), ("План", "Работа")):
            self.create(title, "--folder", folder)
        for name in ("Альфа", "Ясень"):
            (self.html / tab / name).mkdir()
            self.cli("index")

        async def verify(address):
            async with self.browser(address) as (cmd, ev):
                async def rows(folder=""):
                    selector = ('details[data-folder="' + folder + '"] > ul') if folder else "#list"
                    return await ev("Array.from(document.querySelector(" + json.dumps(selector)
                                    + ").children, li => li.querySelector('summary, a').firstChild.textContent)")
                async def switch(name):
                    await ev("document.querySelector(" + json.dumps('[data-tab="' + name + '"]') + ").click()")
                await switch(tab)
                self.assertEqual(await rows(), ["Ясень", "Альфа", "Ящики", "Акты", "Январь", "Апрель"])
                self.assertEqual(await rows(tab + "/Ящики"), ["Ядро", "Акты"])
                await ev("""document.querySelector('details[data-folder="Встречи/Ящики"] > summary').click()""")
                await ev("new Promise(requestAnimationFrame)")
                await ev("var order = document.getElementById('tree-sort'); order.value = 'title';"
                         "order.dispatchEvent(new Event('change'))")
                self.assertEqual(await rows(), ["Акты", "Альфа", "Ясень", "Ящики", "Апрель", "Январь"])
                self.assertEqual(await rows(tab + "/Ящики"), ["Акты", "Ядро"])
                self.assertTrue(await ev("!!document.querySelector('details[open]')"))
                await switch("Работа")
                self.assertEqual(await ev("order.value"), "recent")
                await switch(tab)
                self.assertEqual(await ev("order.value"), "title")
                await cmd("Page.reload")
                for _ in range(100):
                    if await ev("document.querySelector('#tree-sort')?.value === 'title'"):
                        break
                    await asyncio.sleep(.02)
                self.assertEqual(await rows(), ["Акты", "Альфа", "Ясень", "Ящики", "Апрель", "Январь"])
        with self.server() as base:
            for home in (self.index.as_uri(), base + "/"):
                asyncio.run(asyncio.wait_for(verify(home), timeout=30))

    def test_global_search_and_meeting_order(self):
        self.create("2026-02-03 План", section="Встречи")
        self.create("2026-01-10 План", section="Встречи")
        self.create("Памятка")
        self.cli("index")
        result = self.sidebar("#q=" + quote("план"))
        self.assertIn("Найдено: 2", result)
        self.assertEqual(re.findall(r'data-file="([^"]+)"', result), ["Встречи/2026-01-10-plan.html", "Встречи/2026-02-03-plan.html"])
        meetings = self.sidebar("#t=" + quote("Встречи"))
        self.assertEqual(re.findall(r'data-file="([^"]+)"', meetings), ["Встречи/2026-01-10-plan.html", "Встречи/2026-02-03-plan.html"])

    def test_folders_before_notes_and_global_folder_search(self):
        (self.html / "База знаний/hardware/cpu").mkdir(parents=True)
        self.create("Атлас")
        self.cli("index")
        listing = self.sidebar("")
        self.assertLess(listing.index("<summary>hardware</summary>"), listing.index(">Атлас</a>"))
        self.assertIn("<summary>cpu</summary>", listing)
        self.assertIn("hardware/cpu", self.sidebar("#t=work&q=cpu"))
        observe = """<script>
document.getElementById("q").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
</script>"""
        self.index.write_text(self.index.read_text().replace("</body>", observe + "</body>"))
        listing = self.sidebar("#t=work&q=cpu")
        self.assertIn('data-folder="База знаний/hardware/cpu" open', listing)
        self.assertIn('data-folder="База знаний/hardware" open', listing)
        self.assertIn(">Атлас</a>", listing)

    def test_open_nested_result_and_follow_link_on_server(self):
        self.create("Шина", "--folder", "hardware/Шины", "--heading", "Арбитраж", section="Железо")
        root = self.create("Обзор")
        root.write_text(root.read_text().replace("</h1>", '</h1><span class="wl planned" data-target="Шина#Арбитраж">Шина</span>'))
        self.cli("links")
        self.cli("index")
        for query in ("арбитраж", "железо"):
            self.assertIn('data-file="hardware/Шины/shina.html"', self.sidebar("#t=work&q=" + quote(query)))
        address = quote("hardware/Шины/shina.html") + "#" + quote("арбитраж")
        bookmark = "#p=" + quote(address, safe="")
        self.assertIn('data-folder="hardware/Шины" open', self.sidebar(bookmark))
        observe = """<script>
window.addEventListener("load", function () {
  var frame = document.getElementById("view");
  if (frame.contentDocument.querySelector("h1")?.textContent === "Обзор") {
    frame.contentDocument.querySelector("a.wl").click();
  }
  setTimeout(function () {
    var h1 = frame.contentDocument.querySelector("h1");
    if (h1) document.body.dataset.opened = h1.textContent;
    document.body.dataset.bookmark = location.hash;
    var selected = document.querySelector("#list a.on");
    if (selected) selected.dispatchEvent(new MouseEvent("contextmenu", {bubbles: true}));
    document.body.dataset.menuFile = document.getElementById("note-menu").dataset.file || "";
  }, 200);
});
</script>"""
        self.index.write_text(self.index.read_text().replace("</body>", observe + "</body>"))
        with self.server() as base:
            for start in ("#p=" + quote(quote("База знаний/obzor.html"), safe=""), bookmark):
                dom = self.index_dom(start, base=base + "/")
                self.assertIn('data-opened="Шина"', dom)
                self.assertIn('data-menu-file="hardware/Шины/shina.html"', dom)
                self.assertIn(f'data-bookmark="#t=hardware&amp;{bookmark[1:]}"', dom)

    def test_render_validates_flow_and_sequence_and_writes_a_png(self):
        page = self.create("Схемы")
        figures = '<svg class="dia" id="flow"></svg><svg class="dia" id="seq"></svg>'
        source = page.read_text().replace("</h1>", "</h1>" + figures)
        page.write_text(source)
        report = self.cli("check", "--only", page.name, "--render", ok=False)
        self.assertIn("схема flow не нарисована", report)
        self.assertIn("схема seq не нарисована", report)
        draw = """<script>
WIKI.flow("flow", {vw: 300, vh: 180, nodes: {a: {k: "init", x: 100, y: 50},
  b: {k: "final", x: 100, y: 140}}, edges: [{f: "a", t: "b"}]});
WIKI.seq("seq", {parts: [{id: "a", t: "Один"}, {id: "b", t: "Два"}],
  msgs: [{f: "a", t: "b", lab: "Вопрос"}]});
</script>"""
        page.write_text(source.replace("</body>", draw + "</body>"))
        screenshot = self.root / "снимки" / "схемы.png"
        self.cli("check", "--only", page.name, "--screenshot", screenshot, "--height", "600")
        with screenshot.open("rb") as png:
            self.assertEqual(png.read(8), b"\x89PNG\r\n\x1a\n")
