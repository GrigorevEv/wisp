import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from scripts import codex_adapter as adapter


class AdapterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "SKILL.md").write_text("Правила заметок")
        (self.root / "references").mkdir()
        (self.root / "references/html.md").write_text("Правила схем")
        self.program = self.root / "cli.py"
        self.data = dict(command="Что это?", history=[], selection="😀", html="<p>😀</p>")
        self.cancel = threading.Event()

    def run_cli(self):
        return adapter.generate(self.data, self.cancel, skill=self.root,
                                cli=[sys.executable, str(self.program)])

    def test_fresh_context_and_optional_edit(self):
        diagram = {"kind":"flow", "nodes":["А", "Б"], "edges":[{"start":0,"end":1,"label":"шаг"}]}
        for edit in (None, dict(html="<ul><li>Готово</li></ul>", after_block=False),
                     dict(diagram=diagram, caption="Шаг", after_block=True)):
            reply = dict(message="Готово", edit=edit)
            self.program.write_text("import json,sys,pathlib\n"
                f"pathlib.Path({str(self.root / 'input')!r}).write_text(sys.stdin.read())\n"
                f"pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text({json.dumps(reply)!r})")
            self.assertEqual(self.run_cli(), reply)
            context = json.loads((self.root / "input").read_text())
            for key, value in self.data.items():
                self.assertEqual(context[key], value)
            self.assertEqual(context["skill"], "Правила заметок")
            self.data.update(html="<p>Свежий текст</p>", selection="Свежий текст",
                             command="Теперь короче", history=[{"answer":"Готово"}])

    def test_empty_replacement_deletes_selection(self):
        self.data["command"] = "убери этот интерактив"
        reply = dict(message="Выделенный текст удалён.", edit=dict(html="", after_block=False))
        self.program.write_text("import pathlib,sys\n"
            f"pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text({json.dumps(reply)!r})")
        self.assertEqual(self.run_cli(), reply)
        for invalid in (dict(message="", edit=None), dict(reply, edit=dict(html="  ", after_block=False)),
                        dict(reply, edit=dict(html="", after_block=True)), dict(reply, edit={})):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "формат"):
                adapter.validate(invalid)

    def test_invalid_response_error_and_cancellation(self):
        self.program.write_text("import pathlib,sys\npathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text('{}')")
        with self.assertRaisesRegex(ValueError, "формат"):
            self.run_cli()
        self.program.write_text("import sys\nsys.exit('model_not_found')")
        with self.assertRaisesRegex(ValueError, "модел"):
            self.run_cli()
        self.program.write_text("import time\ntime.sleep(60)")
        timer = threading.Timer(.2, self.cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        with self.assertRaisesRegex(ValueError, "отмен"):
            self.run_cli()
