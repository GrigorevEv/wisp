import importlib.util
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts import wiki_html as wiki
from tests.wiki_case import WikiCase


class WikiTest(WikiCase):
    def snapshot(self):
        return {p.relative_to(self.html): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in self.html.rglob("*")}

    def test_migration_layout(self):
        layout = self.legacy_tree()
        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index):
            moves, folders = wiki.migration_layout(self.index.read_text(), *wiki.vault_contents())
        expected = {key: "База знаний/" + key for key in layout}
        expected.update({"hardware/work.html": "Работа/work.html", "meet.html": "Встречи/meet.html",
                         "Работа/plan.html": "Работа/plan.html"})
        self.assertEqual({p.relative_to(self.html).as_posix(): q.relative_to(self.html).as_posix()
                          for p, q in moves.items()}, expected)
        self.assertEqual(set(folders), {"База знаний", "Работа", "Встречи", "База знаний/Работа",
                                        "База знаний/hardware", "База знаний/hardware/empty",
                                        "База знаний/hardware/empty/deep"})

    def test_migration_layout_rejects_occupied_destinations_before_writing(self):
        self.legacy_tree()
        dest = self.html / "Работа/work.html"
        for source in ("Посторонний файл", (self.html / "Работа/plan.html").read_text()):
            dest.write_text(source)
            before = self.snapshot()
            with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index):
                with self.assertRaises(ValueError) as failure:
                    wiki.migration_layout(self.index.read_text(), *wiki.vault_contents())
            self.assertIn("hardware/work.html", str(failure.exception))
            self.assertIn("Работа/work.html", str(failure.exception))
            self.assertEqual(before, self.snapshot())

    def test_rebase_links_across_the_migration(self):
        self.legacy_tree()
        one, work = self.html / "hardware/one.html", self.html / "hardware/work.html"
        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index):
            moves, _ = wiki.migration_layout(self.index.read_text(), *wiki.vault_contents())
            for page, other in ((one, work), (work, one)):
                link = other.name + "?x=1&amp;y=2#пример"
                extra = f'<a href="{link}">Другая</a><img src="../cover.png">'
                source = page.read_text().replace("</h1>", "</h1>" + extra)
                source = wiki.set_json(source, "wiki-tips", {"Другая": other.name + "#пример"})
                revised = wiki.move_note_links(source, page, moves[page], moves)
                href = wiki.relative_href(moves[other], moves[page].parent)
                self.assertIn(f'href="{href}?x=1&amp;y=2#пример">Другая</a>', revised)
                self.assertEqual(wiki.get_json(revised, "wiki-tips"), {"Другая": href + "#пример"})
                home = wiki.relative_href(self.index, moves[page].parent)
                for attr in ("action", "href"):
                    self.assertIn(f'{attr}="{home}"', revised)
                image = wiki.relative_href(self.html / "cover.png", moves[page].parent)
                self.assertIn(f'<img src="{image}">', revised)
                self.assertEqual(wiki.get_json(source, "wiki-meta"), wiki.get_json(revised, "wiki-meta"))
            personal = '<a href="hardware/one.html#пример">Моя ссылка</a>'
            self.assertEqual(wiki.move_note_links(personal, self.index, self.index, moves),
                             f'<a href="{wiki.relative_href(moves[one], self.html)}#пример">Моя ссылка</a>')

    def test_migration_rolls_back_a_failed_publication(self):
        self.legacy_tree()
        before = self.snapshot()
        replace = Path.replace

        def fail_at_index(path, target):
            if target == self.index:
                raise OSError("Сбой записи главной")
            return replace(path, target)

        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index), patch.object(Path, "replace", fail_at_index):
            with self.assertRaisesRegex(OSError, "Сбой записи"):
                wiki.cmd_migrate_tree(None)
        self.assertEqual(self.snapshot(), before)

    def test_migration_recovers_after_process_exit_and_is_idempotent(self):
        layout = self.legacy_tree()
        timestamps = {Path(key).stem: (self.html / key).stat().st_mtime_ns for key in layout}
        script = """
import os, sys
from pathlib import Path
from scripts import wiki_html as w
replace = Path.replace
def interrupt(path, dest):
    result = replace(path, dest)
    if dest == w.HTML_DIR / "Работа/work.html":
        os._exit(79)
    return result
Path.replace = interrupt
sys.argv = ["wiki_html.py", "migrate-tree"]
w.main()
"""
        interrupted = subprocess.run([sys.executable, "-c", script], cwd=self.root, capture_output=True)
        self.assertEqual(interrupted.returncode, 79, interrupted.stderr)
        self.cli("migrate-tree")
        self.cli("check", "--html-only")
        entries = wiki.get_json(self.index.read_text(), "wiki-index")
        self.assertEqual(len(entries), len(layout))
        for entry in entries:
            page = self.html / entry["file"]
            self.assertEqual(page.stat().st_mtime_ns, timestamps[entry["title"]])
            self.assertEqual(entry["updated"], "2001-01-01")
        self.assertFalse((self.html / "hardware").exists())
        self.create("Потом", "--folder", "Своя")
        self.cli("index")
        before = self.snapshot()
        self.cli("migrate-tree")
        self.assertEqual(self.snapshot(), before)

    def linked_notes(self):
        target = self.create("Цель")
        ref = self.create("Ссылка")
        link = '<a class="wl" href="tsel.html#пример"><span><em>подпись</em></span></a>'
        source = ref.read_text().replace("<h2>Пример</h2>", "<h2>Пример</h2>" + link)
        source = source.replace("/* ---------- Схемы страницы:", 'const node = {href: "Цель"};\n/* ---------- Схемы страницы:')
        ref.write_text(source)
        self.cli("links", "--edited", "Ссылка")
        self.cli("index")
        return target, ref

    def test_delete_and_recreate_linked_note(self):
        target, ref = self.linked_notes()
        with self.server() as base:
            self.assertEqual(self.request(base, "DELETE", target)[0], 204)
        self.assertFalse(target.exists())
        self.assertIn('data-target="Цель#пример"><span><em>подпись</em></span></span>', ref.read_text())
        self.assertEqual(wiki.get_json(ref.read_text(), "wiki-tips"), {})
        self.cli("check")
        self.create("Цель")
        self.cli("links", "--edited", "Цель")
        self.cli("index")
        self.assertIn('href="tsel.html#пример"><span><em>подпись</em></span></a>', ref.read_text())
        self.assertEqual(wiki.get_json(ref.read_text(), "wiki-tips"), {"Цель": target.name})
        self.cli("check")

    def test_rename_collision_and_concurrent_index(self):
        target, ref = self.linked_notes()
        with self.server() as base:
            self.assertEqual(self.request(base, "PATCH", target, "Ссылка")[0], 409)
            with ThreadPoolExecutor() as pool:
                rebuild = pool.submit(self.cli, "index")
                status, body = self.request(base, "PATCH", target, "Готово")
                rebuild.result()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["file"], "База знаний/gotovo.html")
        self.assertFalse(target.exists())
        self.assertIn('href="gotovo.html#пример"><span><em>подпись</em></span></a>', ref.read_text())
        self.assertIn("gotovo.html", wiki.get_json(ref.read_text(), "wiki-tips").values())
        self.cli("links")
        self.cli("check")
        with self.server() as base:
            self.assertEqual(self.request(base, "DELETE", ref.with_name("gotovo.html"))[0], 204)
        self.create("Готово")
        self.cli("links", "--edited", "Готово")
        self.assertEqual(wiki.get_json(ref.read_text(), "wiki-tips"), {"Готово": "gotovo.html"})

    def test_failed_publication_restores_every_file(self):
        target, _ = self.linked_notes()
        (target.parent / "hardware").mkdir()
        before = {p: p.read_bytes() for p in self.html.rglob("*.html")}
        replace = Path.replace

        def interrupt(path, destination):
            if destination == self.index:
                raise OSError("Запись индекса прервана")
            return replace(path, destination)

        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index), patch.object(Path, "replace", interrupt):
            for change in ({"title": "Другое"}, {"folder": "База знаний/hardware"}):
                with self.subTest(change=change), self.assertRaises(OSError):
                    wiki.change_note(target, **change)
                self.assertEqual(before, {p: p.read_bytes() for p in self.html.rglob("*.html")})

            with self.assertRaises(OSError):
                wiki.create_empty_note("Другая", "База знаний/hardware")
            self.assertEqual(before, {p: p.read_bytes() for p in self.html.rglob("*.html")})

    def test_check_compares_search_data_and_keeps_good_index(self):
        target = self.create("Тема")
        self.cli("index")
        original = self.index.read_bytes()
        source = target.read_text().replace("<h2>Пример</h2>", "<h2>Сценарий</h2>")
        target.write_text(source)
        self.assertIn("данные поиска", self.cli("check", "--only", "index.html", ok=False))
        meta = wiki.get_json(source, "wiki-meta")
        meta["aliases"] = "алиас"
        target.write_text(wiki.set_json(source, "wiki-meta", meta))
        self.assertIn("списком строк", self.cli("index", ok=False))
        self.assertEqual(self.index.read_bytes(), original)
        target.unlink()
        self.assertIn("данные поиска", self.cli("check", ok=False))

    def test_import_protects_sources_index_and_multiple_drafts(self):
        notes = self.root / "notes"
        notes.mkdir()
        for name in ("index", "B"):
            (notes / (name + ".md")).write_text("# " + name + "\n\nТекст.\n")
        cmd = ["--markdown-root", str(notes), "new"]
        index_before = self.index.read_bytes()
        self.cli(*cmd, "index.md", "--section", "Входящие", "--force", ok=False)
        self.assertEqual(self.index.read_bytes(), index_before)
        draft = self.root / "draft.html"
        self.cli(*cmd, "index.md", "B.md", "--out", str(draft), ok=False)
        self.assertFalse(draft.exists())
        archive_before = (notes / "index.md").read_bytes()
        self.cli(*cmd, "B.md", "--out", str(notes / "index.md"), ok=False)
        self.assertEqual((notes / "index.md").read_bytes(), archive_before)
        live = self.create("Заметка")
        live_before = live.read_bytes()
        self.cli(*cmd, "B.md", "--out", str(live), ok=False)
        self.assertEqual(live_before, live.read_bytes())

    @unittest.skipUnless(importlib.util.find_spec("markdown_it"), "для импорта нужен markdown-it-py")
    def test_import_meeting_and_formatting(self):
        notes = self.root / "archive"
        meetings = notes / "lectures"
        meetings.mkdir(parents=True)
        (meetings / "Встреча.md").write_text(
            "---\naliases: [Созвон]\n---\n# Встреча\n\nОбсудили план.\n\n"
            "## Транскрипт\n\nСм. https://example.org.\n\n"
            "| Поле | Значение |\n|---|---|\n| Этап | Один |\n\n"
            "```text\n[[как в исходнике]]\n```\n")
        self.cli("--markdown-root", str(notes), "new", "lectures/Встреча.md")
        source = (self.html / "Встречи/vstrecha.html").read_text()
        meta = wiki.get_json(source, "wiki-meta")
        self.assertEqual((meta["section"], meta["aliases"]), ("Встречи", ["Созвон"]))
        self.assertIn('href="https://example.org">https://example.org</a>.', source)
        self.assertIn('<div class="tbl"><table', source)
        self.assertIn("[[как в исходнике]]", source)
