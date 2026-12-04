"""End-to-end tests using disposable manuscripts, registry and user profile."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode, urljoin

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class HubTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = self.root / "registry.json"
        self.env = {**os.environ, "HOME": temp.name, "USERPROFILE": temp.name,
                    "LATEX_EDITOR_REGISTRY": str(self.registry), "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("LANG_UI", None)
        self.env.pop("BBL_FILE", None)
        self.port = free_port()
        self.a = self.manuscript("alpha")
        self.b = self.manuscript("beta")

    def manuscript(self, name):
        folder = self.root / name
        folder.mkdir()
        path = folder / "main.tex"
        path.write_bytes((name + "\n").encode())
        return path

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(ROOT / "hub.py"), *map(str, args)],
                                cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def server(self, script="hub.py", *args):
        log = (self.root / "foreground.log").open("w+")
        self.addCleanup(log.close)
        proc = subprocess.Popen([sys.executable, str(ROOT / script), *map(str, args),
                                 "--port", str(self.port)], env=self.env, cwd=ROOT,
                                stdout=log, stderr=subprocess.STDOUT)
        def cleanup():
            proc.terminate()
            proc.wait(timeout=10)
        self.addCleanup(cleanup)
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                if self.request("/")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.03)
        log.seek(0)
        self.fail("server did not start: " + log.read())

    def request(self, path, body=None, headers=None, method=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(method or ("GET" if data is None else "POST"), path, data,
                         {"Content-Type": "application/json", **(headers or {})})
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def api(self, path, body=None, headers=None, status=200):
        code, _, data = self.request(path, body, headers)
        self.assertEqual(code, status, data)
        return json.loads(data)

    def test_independent_load_save_versions_and_backups(self):
        for name in ("alpha", "beta"):
            self.cli("add", name, self.root / name / "main.tex")
        self.server("hub.py", "serve")
        first = self.api("/latexeditor/alpha/api/load")
        other = self.api("/beta/api/load")
        self.assertEqual(first["text"], "alpha\n")
        self.assertEqual(other["text"], "beta\n")
        value = "first\n\u00d8 8 mm\nlast line\n"
        save = {"text": value, "base": first["version"]}
        updated = self.api("/alpha/api/save", save, {"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(self.a.read_bytes(), value.encode())
        self.assertNotEqual(updated["version"], first["version"])
        self.assertEqual(updated, self.api("/latexeditor/alpha/api/version"))
        self.api("/alpha/api/save", save, status=409)
        self.assertEqual(self.api("/latexeditor/beta/api/load"), other)
        self.api("/latexeditor/beta/api/save", {"text": "B\n", "base": other["version"]})
        self.assertEqual(self.api("/beta/api/version")["version"], str(self.b.stat().st_mtime_ns))
        self.assertEqual(self.b.read_bytes(), b"B\n")
        self.assertEqual(self.a.read_bytes(), value.encode())
        for path in (self.a, self.b):
            original, = (path.parent / ".work/backups").glob("*.tex")
            self.assertEqual(original.read_bytes(), (path.parent.name + "\n").encode())

    def test_configured_bbl_is_project_scoped_and_read_only(self):
        bbl = self.root / "build" / "alpha.bbl"
        bbl.parent.mkdir()
        content = "\\begin{thebibliography}{1}\n\\bibitem{first} First.\n\\end{thebibliography}\n"
        bbl.write_text(content, encoding="utf-8")
        self.a.with_suffix(".bbl").write_text("unused", encoding="utf-8")
        self.cli("add", "alpha", self.a, "--bbl", bbl.relative_to(ROOT))
        self.cli("add", "beta", self.b)
        self.assertEqual(json.loads(self.registry.read_text())["alpha"]["bbl"], str(bbl))
        self.server("hub.py", "serve")
        data = self.api("/latexeditor/alpha/api/bbl")
        self.assertEqual(data["text"], content)
        self.assertEqual(self.api("/alpha/api/version")["bbl"], data["version"])
        self.api("/beta/api/bbl?" + urlencode({"path": str(bbl)}), status=404)
        self.api("/alpha/api/bbl", {"text": "edited"}, status=404)
        self.assertEqual(bbl.read_text(encoding="utf-8"), content)
        bbl.unlink()
        self.api("/alpha/api/bbl", status=404)

    def test_auto_bbl_tracks_creation_rebuild_and_removal(self):
        self.server("serve.py", self.a)
        self.api("/api/bbl", status=404)
        original = self.api("/api/version")
        bbl = self.a.with_suffix(".bbl")
        versions = []
        for content in ("first", "rebuilt"):
            bbl.write_text(content, encoding="utf-8")
            data = self.api("/api/bbl")
            self.assertEqual(data["text"], content)
            self.assertEqual(self.api("/api/version"), {**original, "bbl": data["version"]})
            versions.append(data["version"])
        self.assertNotEqual(*versions)
        bbl.unlink()
        self.api("/api/bbl", status=404)
        self.assertEqual(self.api("/api/version"), original)

    def test_served_editor_has_text_accents(self):
        self.server("serve.py", self.a)
        status, _, page = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'if (cmd in TEXT_ACCENTS)', page)
        self.assertIn(b'.normalize("NFC")', page)

    def test_responsive_splitter(self):
        self.server("serve.py", str(self.a))
        status, _, page = self.request("/")
        self.assertEqual(status, 200)
        query = b"(max-width:760px), (orientation:portrait)"
        self.assertIn(b"@media " + query, page)
        self.assertIn(b'window.matchMedia("' + query + b'")', page)
        for hook in (b"touch-action:none", b"cursor:row-resize", b'"pointerdown"',
                     b'"pointermove"', b'"pointerup"', b"setPointerCapture"):
            with self.subTest(hook=hook):
                self.assertIn(hook, page)

    def test_origin_and_static_containment(self):
        self.cli("add", "alpha", self.a)
        self.server("hub.py", "serve")
        self.api("/alpha/api/save", {"text": "other", "force": True},
                 {"Origin": "https://other.example"}, status=403)
        self.assertEqual(self.a.read_bytes(), b"alpha\n")
        self.assertEqual(self.request("/alpha/main.tex")[2], b"alpha\n")
        for path in ("/alpha/../beta/main.tex", "/latexeditor/alpha/%2e%2e/beta/main.tex",
                     "/alpha/..%5cbeta%5cmain.tex", "/unregistered/api/load"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)

    def test_registry_reload_prefix_and_editor_settings(self):
        self.server("hub.py", "serve", "--prefix", "/papers/edit")
        css = "#paper.dbl .main-text{line-height:2}"
        self.cli("add", "alpha", self.a, "--title", "Draft & figures", "--body-marker",
                 r"\bodyspacing", "--extra-css", css, "--registry", self.registry)
        self.assertIn("alpha", self.cli("list"))
        for base in ("/papers/edit/", "/"):
            self.assertIn(b'href="alpha/"', self.request(base)[2])
            status, headers, _ = self.request(base + "alpha")
            self.assertEqual(status, 301)
            self.assertEqual(urljoin("/papers/edit/alpha", headers["Location"]), "/papers/edit/alpha/")
            status, _, page = self.request(base + "alpha/")
            self.assertEqual(status, 200)
            self.assertIn(b"<title>Draft &amp; figures</title>", page)
            self.assertIn(b'data-project-title>Draft &amp; figures<', page)
            self.assertIn(css.encode(), page)
            self.assertIn(json.dumps(r"\bodyspacing").encode(), page)
            self.assertNotIn(b'fetch("/api/', page)
            self.assertEqual(self.api(base + "alpha/api/load")["text"], "alpha\n")
        self.cli("add", "beta", self.b)
        self.assertEqual(self.api("/papers/edit/beta/api/load")["text"], "beta\n")
        self.cli("remove", "alpha")
        self.assertEqual(self.request("/alpha/")[0], 404)
        self.assertTrue(self.a.exists())

    def test_project_languages_are_independent_of_index_language(self):
        self.cli("add", "alpha", self.a, "--lang", "zh")
        self.cli("add", "beta", self.b)
        self.assertEqual(json.loads(self.registry.read_text(encoding="utf-8"))["alpha"]["lang"], "zh")
        self.server("hub.py", "serve")
        self.assertIn(b'<html lang="en">', self.request("/")[2])
        self.assertIn(b"<h1>LaTeX projects</h1>", self.request("/")[2])
        for name, lang, render, loading, zoom, progress in (
            ("alpha", "zh", "刷新预览", "加载中…", "缩小预览", "已审阅 {0} · 剩余 {1}"),
            ("beta", "en", "Render", "Loading…", "Zoom preview out", "Reviewed {0} · Left {1}"),
        ):
            with self.subTest(name=name):
                page = self.request(f"/latexeditor/{name}/")[2].decode()
                self.assertIn(f'<html lang="{lang}">', page)
                self.assertIn(f'>{render}</button>', page)
                self.assertIn(f'id="status">{loading}</span>', page)
                self.assertIn(f'aria-label="{zoom}"', page)
                settings = json.loads(page.split("const projectSettings = ", 1)[1].split(";\n", 1)[0])
                self.assertEqual(settings["lang"], lang)
                self.assertEqual(settings["strings"]["progress"], progress)

    def test_single_project_language_environment(self):
        self.env["LANG_UI"] = "zh"
        self.server("serve.py", self.a)
        page = self.request("/")[2].decode()
        self.assertIn('<html lang="zh">', page)
        self.assertIn("<title>LaTeX 网页编辑器</title>", page)

    def test_image_metadata_from_both_mounts(self):
        images = self.root / "images"
        images.mkdir()
        (images / "Fig 1.png").write_bytes(b"png fixture")
        self.cli("add", "alpha", self.a, "--image-dir", images)
        self.cli("add", "beta", self.b)
        self.server("hub.py", "serve")
        for route in ("/alpha/", "/latexeditor/alpha/"):
            for mount in ("/latexeditor/alpha/", "/alpha/"):
                image = mount + "Fig%201.png"
                params = urlencode({"path": image})
                version = self.api(route + "api/image-meta?" + params)[image]
                self.assertTrue(version)
                status, headers, content = self.request(route + "Fig%201.png?v=" + version)
                self.assertEqual((status, content), (200, b"png fixture"))
                self.assertIn("immutable", headers["Cache-Control"])
                self.assertIsNone(self.api("/beta/api/image-meta?" + params)[image])
        self.assertEqual(self.request("/beta/Fig%201.png")[0], 404)

    def test_rejects_shared_write_targets(self):
        self.cli("add", "alpha", self.a)
        for args in (("beta", self.a), ("beta", self.b, "--review-state", self.a)):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(ROOT / "hub.py"), "add", *map(str, args)],
                                        cwd=ROOT, env=self.env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("multiple write targets", result.stderr)
                self.assertEqual(set(json.loads(self.registry.read_text())), {"alpha"})

    def test_review_state_stays_with_its_project(self):
        for name, path in (("alpha", self.a), ("beta", self.b)):
            baseline = path.with_name("old.tex")
            baseline.write_bytes(b"shared baseline content\n")
            self.cli("add", name, path, "--review-baseline", baseline)
        self.server("hub.py", "serve")
        digest = self.api("/alpha/api/review/baseline")["sha256"]
        self.api("/alpha/api/review/state", {"baseline": digest, "keep": "change-1"})
        self.assertEqual(self.api("/latexeditor/alpha/api/review/state")["kept"], ["change-1"])
        self.assertEqual(self.api("/beta/api/review/state")["kept"], [])

    def test_single_project_example(self):
        backups = self.root / "example-backups"
        for key in ("TEX_FILE", "REVIEW_BASELINE", "REVIEW_STATE"):
            self.env.pop(key, None)
        self.env["BACKUP_DIR"] = str(backups)
        self.server("serve.py")
        self.assertIn(b'<title>LaTeX web editor</title>', self.request("/")[2])
        example = ROOT / "example/manuscript.tex"
        data = self.api("/api/load")
        self.assertEqual(data["text"], example.read_text(encoding="utf-8"))
        self.assertEqual(data["name"], example.name)
        backup, = backups.glob("*.tex")
        self.assertEqual(backup.read_bytes(), example.read_bytes())

    def test_single_project_cli_overrides_environment(self):
        self.env.update(LANG_UI="zh", TEX_FILE=str(self.b), BACKUP_DIR=str(self.root / "env-backups"),
                        REVIEW_BASELINE=str(self.a), REVIEW_STATE=str(self.root / "env-state.json"))
        self.server("serve.py", self.a, "--lang", "en", "--backups", self.root / "cli-backups", "--baseline", self.b)
        self.assertIn(b'<html lang="en">', self.request("/")[2])
        loaded = self.api("/api/load")
        self.assertEqual(loaded["text"], "alpha\n")
        self.api("/api/save", {"text": "edited\n", "base": loaded["version"]})
        self.assertEqual(self.a.read_bytes(), b"edited\n")
        self.assertEqual(self.b.read_bytes(), b"beta\n")
        baseline = self.api("/api/review/baseline")
        self.assertEqual(baseline["text"], "beta\n")
        self.api("/api/review/state", {"baseline": baseline["sha256"], "keep": "1"})
        self.assertTrue((self.root / "env-state.json").is_file())
        self.assertTrue((self.root / "cli-backups").is_dir())
        self.assertFalse((self.root / "env-backups").exists())

    def test_detached_lifecycle(self):
        self.cli("add", "alpha", self.a)
        self.assertEqual(self.cli("status").strip(), "Stopped")
        self.addCleanup(self.cli, "stop")
        started = self.cli("start", "--port", self.port, "--lang", "zh")
        index = self.request("/")[2].decode()
        self.assertIn('<html lang="zh">', index)
        self.assertIn("<h1>LaTeX 项目</h1>", index)
        self.assertIn("Running (PID", started)
        self.assertEqual(self.cli("status"), started)
        self.assertEqual(self.cli("start", "--port", self.port), started)
        self.assertEqual(self.api("/alpha/api/load")["text"], "alpha\n")
        directory = self.root / ".latex-web-editor"
        record = json.loads((directory / "hub.pid").read_text())
        self.assertIn(str(record["pid"]), started)
        self.assertTrue((directory / "hub.log").is_file())
        self.cli("stop")
        self.assertEqual(self.cli("status").strip(), "Stopped")
        self.assertFalse((directory / "hub.pid").exists())
        # Stale metadata holding the test runner's PID must never signal it.
        record["pid"] = os.getpid()
        (directory / "hub.pid").write_text(json.dumps(record))
        self.assertEqual(self.cli("stop").strip(), "Stopped")


if __name__ == "__main__":
    unittest.main()
