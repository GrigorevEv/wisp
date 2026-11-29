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

    def test_fresh_context_and_four_results(self):
        for action in ("answer", "replace", "append_diagram", "replace_diagram"):
            diagram = {"kind":"flow", "nodes":["А", "Б"], "edges":[{"start":0,"end":1,"label":"шаг"}]}
            reply = dict(action=action, text="Готово", diagram=diagram if "diagram" in action else None)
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
        reply = dict(action="replace", text="", diagram=None)
        self.program.write_text("import pathlib,sys\n"
            f"pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_text({json.dumps(reply)!r})")
        self.assertEqual(self.run_cli(), reply)
        for invalid in (dict(reply, action="answer"), dict(reply, text="  "), dict(reply, text=None),
                        dict(reply, action="append_diagram")):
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
