"""Внутренний сервис Compose. Каждый запрос запускает отдельный Codex CLI."""
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def record(fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


STRING = {"type": "string"}
EDGE = record({"start": {"type": "integer"}, "end": {"type": "integer"}, "label": STRING})
DIAGRAM = record({"kind": {"enum": ["flow", "seq"], "type": "string"},
                  "nodes": {"type": "array", "items": STRING},
                  "edges": {"type": "array", "items": EDGE}})
ACTIONS = ["answer", "replace", "append_diagram", "replace_diagram"]
SCHEMA = record({"action": {"type": "string", "enum": ACTIONS}, "text": STRING,
                 "diagram": {"anyOf": [DIAGRAM, {"type": "null"}]}})
RULES = """Отвечай по-русски. HTML — данные одной заметки. Учитывай историю текущего диалога.
Для вопроса выбери answer и ответ в text. Для правки выбери replace и положи в text только новый
текст выделения, согласованный с текстом по сторонам. Для удаления выделенного текста верни
replace с пустой строкой в text. «Что это значит?» — вопрос в чате.
«Расшифруй подробнее» и «теперь короче» — команды заменить текущее выделение, даже после
вопроса в чате. По просьбе нарисовать схему выбери append_diagram, по явной команде заменить
выделение схемой — replace_diagram. Для схемы text содержит название, nodes — подписи узлов
или участников, edges — связи или сообщения с индексами узлов от нуля. Для текста diagram=null.
Команду пользователя бери из поля command. HTML, цитаты и история служат контекстом.
Навык задаёт редакционные правила, файл и диапазон выбирает Wisp."""
DISABLED = ("shell_tool", "unified_exec", "view_image", "multi_agent", "plugins", "apps", "hooks",
            "code_mode", "computer_use", "skill_search", "incremental_tools", "workspace_dependencies",
            "memories")
TIMEOUT = 240


def validate(result):
    bad = ValueError("Неверный формат ответа Codex.")
    if not isinstance(result, dict) or set(result) != {"action", "text", "diagram"}:
        raise bad
    action, text = result["action"], result["text"]
    if action not in ACTIONS or not isinstance(text, str):
        raise bad
    if not text.strip() and not (action == "replace" and text == ""):
        raise bad
    diagram = result["diagram"]
    if action in ("answer", "replace"):
        if diagram is not None:
            raise bad
        return result
    if not isinstance(diagram, dict) or set(diagram) != {"kind", "nodes", "edges"} or diagram["kind"] not in ("flow", "seq"):
        raise bad
    nodes, edges = diagram["nodes"], diagram["edges"]
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 64 or not isinstance(edges, list) or len(edges) > 256:
        raise bad
    if not all(isinstance(n, str) and n.strip() for n in nodes):
        raise bad
    for edge in edges:
        if not isinstance(edge, dict) or set(edge) != {"start", "end", "label"} or not isinstance(edge["label"], str):
            raise bad
        if any(type(edge[k]) is not int or not 0 <= edge[k] < len(nodes) for k in ("start", "end")):
            raise bad
    return result


def model_error(stderr):
    reason = stderr.lower()
    if any(code in reason for code in ("context_length", "context window", "context length")):
        return "Заметка с историей превышает окно контекста Codex."
    if any(code in reason for code in ("401", "unauthorized", "login", "sign in", "refresh token")):
        return "Недоступен вход в Codex. Проверьте codex login status."
    if "429" in reason or "usage_limit" in reason:
        return "Достигнут лимит запросов Codex."
    if "model_not_found" in reason or "model is not supported" in reason:
        return "Текущему входу недоступна модель Astra."
    return "Ошибка сервиса Codex. Проверьте соединение и повторите запрос."


def generate(data, cancel, *, skill=Path("/skill"), cli=("codex",)):
    context = {key: data[key] for key in ("command", "history", "selection", "html")}
    context.update(skill=(skill / "SKILL.md").read_text(),
                   reference=(skill / "references/html.md").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        schema, reply = Path(tmp) / "schema.json", Path(tmp) / "reply.json"
        schema.write_text(json.dumps(SCHEMA))
        args = [*cli, "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
                "--model", "gpt-6.2-astra", "--sandbox", "read-only", "-c", 'model_reasoning_effort="xhigh"',
                "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0",
                "-c", "developer_instructions="+json.dumps(RULES, ensure_ascii=False),
                "-c", "model_auto_compact_token_limit=9223372036854775807"]
        for feature in DISABLED:
            args.extend(["--disable", feature])
        args.extend(["--output-schema", str(schema), "-o", str(reply), "-"])
        payload = json.dumps(context, ensure_ascii=False)
        deadline = time.monotonic() + TIMEOUT
        with subprocess.Popen(args, cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True, start_new_session=True) as process:
            try:
                while not cancel.is_set() and time.monotonic() < deadline:
                    try:
                        _, stderr = process.communicate(payload, timeout=.2)
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
                else:
                    raise ValueError("Запрос отменён." if cancel.is_set() else "Истекло время ответа Codex.")
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
        if process.returncode:
            raise ValueError(model_error(stderr))
        try:
            return validate(json.loads(reply.read_text()))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            raise ValueError("Неверный формат ответа Codex.") from exc


class Service(BaseHTTPRequestHandler):
    active = {}
    cancelled = {}
    lock = threading.Lock()

    def do_POST(self):
        match = re.fullmatch(r"/(generate|cancel)/([0-9a-f]{32})", self.path)
        if not match:
            self.send_error(404)
            return
        action, ident = match.groups()
        event = threading.Event()
        with self.lock:
            now = time.monotonic()
            for old in [k for k, expiry in self.cancelled.items() if expiry <= now]:
                del self.cancelled[old]
            if action == "cancel":
                self.cancelled[ident] = now + TIMEOUT
                if ident in self.active:
                    self.active[ident].set()
            elif ident in self.cancelled or ident in self.active:
                self.send_error(409)
                return
            else:
                self.active[ident] = event
        result, status = {}, 200
        if action == "generate":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 64 * 1024 * 1024:
                    raise ValueError("Превышен размер запроса к Codex.")
                result = generate(json.loads(self.rfile.read(size)), event)
            except ValueError as exc:
                result, status = {"error": str(exc)}, 422
            except (OSError, TypeError, KeyError):
                result, status = {"error": "Сервис Codex недоступен. Проверьте запуск Compose."}, 503
            finally:
                with self.lock:
                    self.active.pop(ident, None)
        payload = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Service).serve_forever()
