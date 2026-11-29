FROM python:3.13-alpine AS cli
ARG TARGETARCH
RUN python - <<'PY'
import base64, hashlib, os, shutil, tarfile, tempfile, urllib.request
packages = {
    "amd64": ("x64", "YJq6Wz3PFXV5LZ0OQc3/o+gpM3pLmQ/8n8uM2zF/m0O/8zED+uSPT8Ln1KGRrqR8Q6eon9YdWlhueAunVTZ+eg=="),
    "arm64": ("arm64", "qLH5VdeTkPlknWgKkU11IlGMyyxKXp9vcj65libT3Zp4P3Kt7gEbK4YDXlDBqWtA09+fGnIUpWERs6BaNo86DA=="),
}
arch, digest = packages[os.environ["TARGETARCH"]]
url = f"https://registry.npmjs.org/@openai/codex/-/codex-0.172.0-linux-{arch}.tgz"
with tempfile.TemporaryFile() as archive:
    with urllib.request.urlopen(url) as response:
        shutil.copyfileobj(response, archive)
    archive.seek(0)
    assert hashlib.file_digest(archive, "sha512").digest() == base64.b64decode(digest)
    archive.seek(0)
    with tarfile.open(fileobj=archive) as package:
        binary, = [m for m in package if m.isfile() and m.name.endswith("/codex")]
        with open("/usr/local/bin/codex", "wb") as out:
            shutil.copyfileobj(package.extractfile(binary), out)
os.chmod("/usr/local/bin/codex", 0o755)
PY
RUN test "$(codex --version)" = "codex-cli 0.172.0"

FROM python:3.13-alpine
COPY --from=cli /usr/local/bin/codex /usr/local/bin/codex
COPY codex_adapter.py /app/codex_adapter.py
WORKDIR /tmp
CMD ["python", "/app/codex_adapter.py"]
