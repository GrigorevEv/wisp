import json
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts import wiki_html as wiki
from tests.wiki_case import WikiCase


class DirectoryTest(WikiCase):
    def command(self, base, action, folder, name=None, *, origin=None):
        data = {"action": action, "folder": folder}
        if name is not None:
            data["name"] = name
        request = Request(base + "/directories", data=json.dumps(data).encode(),
                          headers={"Origin": origin or base, "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def test_create_collision_and_empty_deletion(self):
        with self.server() as base:
            for parent, name in (("", "Работа"), ("", "Встречи"), ("Работа", "Архив"), ("Встречи", "Архив")):
                folder = (Path(parent) / name).as_posix()
                self.assertEqual(self.command(base, "create", parent, name), (200, {"folder": folder}))
                self.assertTrue((self.html / folder).is_dir())
            index = self.index.read_bytes()
            self.assertEqual(self.command(base, "create", "Работа", "Архив")[0], 409)
            self.assertEqual(self.command(base, "rename", "Встречи", "Работа")[0], 409)
            self.assertIn("переместите или удалите", self.command(base, "delete", "Встречи")[1])
            hidden = self.html / "Работа/Архив/.local"
            hidden.touch()
            self.assertEqual(self.command(base, "delete", "Работа/Архив")[0], 409)
            self.assertEqual(self.index.read_bytes(), index)
            hidden.unlink()
            for folder in ("Работа/Архив", "Встречи/Архив", "Встречи", "Работа"):
                self.assertEqual(self.command(base, "delete", folder)[0], 200)
                self.assertFalse((self.html / folder).exists())
        self.assertEqual(wiki.get_json(self.index.read_text(), "wiki-folders"), [])

    def test_rename_rewrites_paths_inside_and_outside_the_directory(self):
        page = self.create("План", "--folder", "Работа/Архив/Зима")
        sibling = self.create("Сводка", "--folder", "Работа/Архив")
        ref = self.create("Обзор", "--folder", "Встречи")
        (page.parent / "карта.png").write_bytes(b"cover")
        empty = page.parent / "Пусто"
        empty.mkdir()
        page.write_text(page.read_text().replace("</h1>", '</h1><img src="%D0%BA%D0%B0%D1%80%D1%82%D0%B0.png">'))
        for path in (ref, sibling, self.index):
            href = wiki.relative_href(page, path.parent)
            source = path.read_text().replace("</body>", f'<a href="{href}?x=1#пример">План</a></body>')
            if path != self.index:
                source = wiki.set_json(source, "wiki-tips", {"План": href})
            path.write_text(source)
        self.cli("index", "--html-only")
        empty_key = empty.relative_to(self.html).as_posix()
        empty_stamp = wiki.get_json(self.index.read_text(), "wiki-folder-times")[empty_key]
        # После удаления содержимого время каталога может отличаться от сохранённого.
        (empty / "черновик").touch()
        (empty / "черновик").unlink()
        mtime = page.stat().st_mtime_ns
        with self.server() as base:
            for old, name in (("Работа/Архив", "Архив #1"), ("Работа", "Бюро")):
                destination = (Path(old).parent / name).as_posix()
                self.assertEqual(self.command(base, "rename", old, name), (200, {"folder": destination}))
                page = self.html / destination / page.relative_to(self.html / old)
                sibling = self.html / destination / sibling.relative_to(self.html / old)
                self.assertFalse((self.html / old).exists())
                self.assertTrue((page.parent / "Пусто").is_dir())
                times = wiki.get_json(self.index.read_text(), "wiki-folder-times")
                self.assertNotIn(empty_key, times)
                empty_key = (page.parent / "Пусто").relative_to(self.html).as_posix()
                self.assertEqual(times[empty_key], empty_stamp)
                self.assertEqual((page.parent / "карта.png").read_bytes(), b"cover")
                self.assertIn('src="%D0%BA%D0%B0%D1%80%D1%82%D0%B0.png"', page.read_text())
                self.assertEqual(page.stat().st_mtime_ns, mtime)
                for path in (ref, sibling, self.index):
                    self.assertIn(f'href="{wiki.relative_href(page, path.parent)}?x=1#пример"', path.read_text())
                    if path != self.index:
                        self.assertEqual(wiki.get_json(path.read_text(), "wiki-tips"),
                                         {"План": wiki.relative_href(page, path.parent)})
                indexed = {e["title"]: e["file"] for e in wiki.get_json(self.index.read_text(), "wiki-index")}
                self.assertEqual(indexed["План"], page.relative_to(self.html).as_posix())
                self.cli("check", "--html-only")

    def test_refuses_invalid_names_and_paths(self):
        (self.html / "Наружу").symlink_to(self.root, target_is_directory=True)
        with self.server() as base:
            self.assertEqual(self.command(base, "create", "", "А", origin="http://example.invalid")[0], 403)
            for parent, name in (("..", "А"), ("Наружу", "А"), ("", "А/Б"), ("", "  "), ("", ".draft")):
                self.assertEqual(self.command(base, "create", parent, name)[0], 400)
            self.assertEqual(self.command(base, "delete", "")[0], 400)
            self.assertEqual(self.command(base, "create", "Пропал", "А")[0], 404)
        self.assertFalse((self.root / "А").exists())

    def test_publication_error_restores_tree_and_files(self):
        page = self.create("Заметка", "--folder", "Работа/Архив")
        ref = self.create("Обзор")
        href = wiki.relative_href(page, ref.parent)
        ref.write_text(ref.read_text().replace("</h1>", f'</h1><a href="{href}">Ссылка</a>'))
        self.cli("index")
        before = {p: p.read_bytes() for p in (self.index, page, ref)}
        original_replace = Path.replace

        def fail_at_index(path, target):
            if target == self.index:
                raise OSError("Ошибка записи")
            return original_replace(path, target)

        with patch.multiple(wiki, HTML_DIR=self.html, INDEX=self.index), patch.object(Path, "replace", fail_at_index):
            with self.assertRaisesRegex(OSError, "Ошибка записи"):
                wiki.change_directory("rename", "Работа", "Другая")
        self.assertFalse((self.html / "Другая").exists())
        self.assertEqual(before, {p: p.read_bytes() for p in before})
