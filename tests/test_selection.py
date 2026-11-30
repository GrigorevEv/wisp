import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import wiki_html as wiki
from scripts import selection
from tests.wiki_case import WikiCase


SOURCE = ('<div class="wrap"><section id="тема"><p>слово, слово '
          '<a href="#тема">ссылка &amp; 😀</a> хвост</p>\r\n<p>новый абзац</p></section></div>')


class SelectionTest(unittest.TestCase):
    def select(self, source, first, start, last, end, quote):
        doc = selection.Document(source)
        return doc.select({"start": [source.index(first), start], "end": [source.index(last), end],
                           "quote": quote, "revision": doc.revision})

    def test_range_and_relocation(self):
        for first, i, last, j, quote, raw in [
            ("слово,", 7, "слово,", 12, "слово", "слово"),
            ("ссылка &", 0, "ссылка &", 6, "ссылка", "ссылка"),
            ("ссылка &", 7, "ссылка &", 8, "&", "&amp;"),
            ("ссылка &", 9, "ссылка &", 11, "😀", "😀"),
            (" хвост", 1, "новый абзац", 5, "хвост\nновый", "хвост</p>\r\n<p>новый")]:
            target = self.select(SOURCE, first, i, last, j, quote)
            self.assertEqual(target.raw, raw)
            fresh = SOURCE.replace('<section id="тема">', '<section id="тема"><p>Ещё абзац.</p>')
            a, b = target.locate(selection.Document(fresh))
            self.assertEqual(fresh[a:b], raw)
            if quote == "слово":
                self.assertGreater(a, fresh.index("слово"))
            self.assertEqual(fresh[:a].encode()+raw.encode()+fresh[b:].encode(), fresh.encode())

    def test_disappeared_changed_ambiguous_and_surrogate(self):
        target = self.select(SOURCE, "слово,", 7, "слово,", 12, "слово")
        for source in (SOURCE.replace("слово, слово ", "было "), SOURCE.replace("<p>новый абзац</p>",
                       SOURCE[SOURCE.index("<p>"):SOURCE.index("</p>")+4])):
            with self.assertRaises(selection.Conflict):
                target.locate(selection.Document(source))
        changed = selection.Document(SOURCE.replace("слово, слово ", "слово, новое "))
        with self.assertRaises(selection.Conflict) as caught:
            target.locate(changed)
        self.assertEqual(caught.exception.fresh.raw, "новое")
        with self.assertRaises(ValueError):
            self.select(SOURCE, "ссылка &", 9, "ссылка &", 10, "😀")
        target = self.select(SOURCE,"ссылка &",0,"ссылка &",6,"ссылка")
        edited = selection.Document(SOURCE.replace("хвост","другой конец"))
        a,b = target.locate(edited)
        self.assertEqual(edited.source[a:b],"ссылка")

    def test_nested_file_preserves_bytes_outside_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "папка/заметка.html"
            note.parent.mkdir()
            note.write_bytes(SOURCE.encode())
            source = note.read_bytes().decode()
            target = self.select(source, "слово,", 7, "слово,", 12, "слово")
            a, b = target.locate(selection.Document(source))
            revised = (source[:a]+"правка"+source[b:]).encode()
            self.assertEqual(revised, note.read_bytes().replace("слово, слово".encode(),
                                                                 "слово, правка".encode()))

    def test_undo_deletion_relocates_empty_paragraph_and_preserves_other_edits(self):
        doc = selection.Document(SOURCE)
        target = self.select(SOURCE, "новый абзац", 0, "новый абзац", 11, "новый абзац")
        change = selection.edit(doc, target, dict(action="replace", text="", diagram=None))
        self.assertIsNone(change.target)
        self.assertIn("<p></p>", change.source)
        other_edit = change.source.replace(" хвост", " конец")
        self.assertEqual(change.undo(selection.Document(other_edit)), SOURCE.replace(" хвост", " конец"))
        occupied = other_edit.replace("<p></p>", "<p>Чужая правка</p>")
        with self.assertRaises(selection.Conflict):
            change.undo(selection.Document(occupied))

    def test_html_edit_checks_fragment_before_writing(self):
        doc = selection.Document(SOURCE)
        target = self.select(SOURCE, "слово,", 7, "слово,", 12, "слово")
        for markup in ("<table><tr></table>", "<b>Конец", '<form action="/"><input></form>'):
            with self.subTest(markup=markup), self.assertRaises(ValueError):
                selection.edit(doc, target, dict(message="Готово", edit=dict(html=markup, after_block=False)))
        markup = '<ul><li><code>А &lt; Б</code></li></ul>'
        change = selection.edit(doc, target, dict(message="Пример", edit=dict(html=markup, after_block=True)))
        self.assertIn("</p>"+markup, change.source)
        self.assertEqual(change.target.quote, "слово")
        self.assertEqual(change.undo(selection.Document(change.source)), SOURCE)
        full = self.select(SOURCE, "новый абзац", 0, "новый абзац", 11, "новый абзац")
        change = selection.edit(doc, full, dict(message="Список", edit=dict(html=markup, after_block=False)))
        self.assertEqual(change.source, SOURCE.replace("<p>новый абзац</p>", markup))
        self.assertEqual(change.undo(selection.Document(change.source)), SOURCE)

    def test_text_diagrams_and_exact_inverse(self):
        source = SOURCE + wiki.block(wiki.TEMPLATE.read_text(), "script", "wiki-engine")[0]
        target = self.select(source, "слово,", 7, "слово,", 12, "слово")
        doc = selection.Document(source)
        text = {"action":"replace", "text":"А < Б", "diagram":None}
        change = selection.edit(doc, target, text)
        self.assertIn("слово, А &lt; Б", change.source)
        self.assertEqual(change.undo(selection.Document(change.source)), source)
        for action, kind in (("append_diagram", "seq"), ("replace_diagram", "flow")):
            diagram = {"kind":kind,"nodes":["А","Б"],"edges":[{"start":0,"end":1,"label":"шаг"}]}
            result = {"action":action,"text":"Связь","diagram":diagram}
            change = selection.edit(doc, target, result)
            if action == "append_diagram":
                self.assertIn("хвост</p><figure", change.source)
                self.assertIn("слово, слово", change.source)
            else:
                self.assertIn("слово, </p><figure", change.source)
                self.assertIn('</figure><p> <a href=', change.source)
            self.assertEqual(change.undo(selection.Document(change.source)), source)
            self.assertNotEqual(change.diagram_id, selection.edit(doc, target, result).diagram_id)
            if wiki.chrome_bin():
                with tempfile.TemporaryDirectory() as tmp:
                    note = Path(tmp) / "note.html"
                    note.write_text('<meta charset=utf-8>' + change.source)
                    dom, errors = wiki.render_page(note, wiki.chrome_bin())
                    self.assertFalse(errors)
                    self.assertRegex(dom, r'<svg[^>]+data-rendered="[1-9]')
                    self.assertNotIn('data-errors="', dom)
            diagram["edges"][0]["end"] = 99
            with self.assertRaises(ValueError):
                selection.edit(doc, target, result)


class SelectionSaveTest(WikiCase):
    def test_chat_preserves_legacy_files_until_migration(self):
        self.legacy_tree()
        page = self.html / "hardware/one.html"
        before = (page.read_bytes(), self.index.read_bytes())
        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index):
            with self.assertRaisesRegex(ValueError, "migrate-tree"):
                wiki.save_selection(page, lambda document: document.source)
        self.assertEqual((page.read_bytes(), self.index.read_bytes()), before)

    def test_search_undo_concurrent_edit_and_rollback(self):
        page = self.html / "папка" / self.create("Тема", "--folder", "папка").name
        self.cli("index")
        previous_time = wiki.get_json(self.index.read_text(), "wiki-index")[0]["updatedAt"]
        with patch.object(wiki, "HTML_DIR", self.html), patch.object(wiki, "INDEX", self.index):
            doc = selection.Document(page.read_bytes().decode())
            run = next(r for r in doc.runs.values() if doc.source[r.start:r.end] == "Тема"
                       and any(e.tag == "p" for e in r.stack))
            target = doc.span(run.start, run.end)
            changes = []
            def revise(current):
                changes.append(selection.edit(current, target, {"action":"replace","text":"Пояснение","diagram":None}))
                return changes[-1].source
            _, entry = wiki.save_selection(page, revise)
            self.assertGreater(entry["updatedAt"], previous_time)
            self.assertIn("Пояснение", entry["text"])
            self.assertEqual(entry["summary"], "Пояснение")
            self.assertEqual(wiki.get_json(self.index.read_text(), "wiki-index"), [entry])
            page.write_text(page.read_text().replace("</section>", "<p>Чужая правка</p></section>"))
            _, entry = wiki.save_selection(page, changes[-1].undo)
            self.assertNotIn("Пояснение", entry["text"])
            self.assertIn("Чужая правка", entry["text"])
            self.assertEqual(entry["summary"], "Тема")
            before = [p.read_bytes() for p in (page, self.index)]
            replace = Path.replace
            def fail_index(path, dst):
                if dst == self.index:
                    raise OSError("сбой публикации")
                return replace(path, dst)
            with patch.object(Path, "replace", fail_index), self.assertRaises(OSError):
                wiki.save_selection(page, revise)
            self.assertEqual([p.read_bytes() for p in (page, self.index)], before)
