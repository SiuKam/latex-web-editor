#!/usr/bin/env python3
"""Local server for the split-view LaTeX web editor. Python standard library only.

    python3 serve.py                              # edits example/manuscript.tex
    python3 serve.py path/to/paper.tex            # edits your own file
    python3 serve.py paper.tex --baseline old.tex # enables review mode

Then open http://127.0.0.1:8765/ . The server listens on 127.0.0.1 only.

Configuration (command-line options override environment variables):
    TEX_FILE         .tex file to edit        (default: example/manuscript.tex)
    PORT             port                     (default: 8765)
    BACKUP_DIR       backup folder            (default: <tex folder>/backups)
    REVIEW_BASELINE  .tex file to compare against in review mode (default: none)
    REVIEW_STATE     JSON file for kept changes (default: next to the baseline)
"""
import argparse
import html
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, unquote, urlsplit

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
EDITOR = HERE / "editor.html"
UI_STRINGS = json.loads((HERE / "ui_strings.json").read_text(encoding="utf-8"))
BACKUP_EVERY_S = 600


def atomic_text(path, text):
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                         dir=path.parent, delete=False)
    try:
        with stream:
            stream.write(text)
        if os.name != "nt" and path.exists():
            os.chmod(stream.name, stat.S_IMODE(path.stat().st_mode))
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


class Project:
    def __init__(self, tex, *, backup_dir=None, review_baseline=None, review_state=None,
                 image_dir=None, title=None, body_start_markers=(), extra_css="", allowed_hosts=(),
                 name=None, lang="en", bbl=None):
        if lang not in ("en", "zh"):
            raise ValueError("lang must be en or zh")
        self.lang = lang
        self.name = name
        self.tex = Path(tex).expanduser().resolve()
        self.root = self.tex.parent
        self.bbl = Path(bbl).expanduser().resolve() if bbl else self.tex.with_suffix(".bbl")
        self.backups = Path(backup_dir).expanduser().resolve() if backup_dir else self.root / "backups"
        self.image_root = Path(image_dir).expanduser().resolve() if image_dir else self.root
        self.baseline = Path(review_baseline).expanduser().resolve() if review_baseline else None
        self.state = Path(review_state).expanduser().resolve() if review_state else None
        if self.baseline and not self.state:
            self.state = self.baseline.with_suffix(".review_state.json")
        self.title = title
        self.markers = body_start_markers
        self.extra_css = extra_css
        self.allowed_hosts = {host.lower() for host in allowed_hosts}
        self.lock = Lock()
        self.last_backup = 0.0

    def version(self):
        return str(self.tex.stat().st_mtime_ns) if self.tex.exists() else "0"

    def bbl_path(self):
        # A build may create the file after startup. Refuse redirected paths.
        if self.bbl.resolve() != self.bbl or not self.bbl.is_file():
            raise FileNotFoundError
        return self.bbl

    def backup(self, force=False):
        now = time.time()
        if not self.tex.exists() or (not force and now - self.last_backup < BACKUP_EVERY_S):
            return
        self.backups.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S")
        target = self.backups / f"{self.tex.stem}_{stamp}.tex"
        if target.exists():
            target = self.backups / f"{self.tex.stem}_{stamp}_{time.time_ns()}.tex"
        shutil.copy2(self.tex, target)
        self.last_backup = now

    def read_baseline(self):
        if self.baseline is None:
            raise FileNotFoundError
        data = self.baseline.read_bytes()
        return data.decode("utf-8"), sha256(data).hexdigest()

    def kept_changes(self, digest):
        if self.state.exists():
            state = json.loads(self.state.read_text(encoding="utf-8"))
            if state.get("baseline") == digest:
                return set(state["kept"])
        return set()

    def page(self):
        page = EDITOR.read_text(encoding="utf-8")
        strings = UI_STRINGS[self.lang]
        settings = {"project": self.name, "markers": self.markers, "css": self.extra_css,
                    "lang": self.lang, "strings": strings}
        config = json.dumps(settings, ensure_ascii=False).replace("<", r"\u003c")
        markup, script = page.split("/* project settings */ {}", 1)
        labels = {**strings, "lang": self.lang, "pageTitle": self.title or strings["editor"]}
        if self.title:
            markup = markup.replace('id="docName">LaTeX<', 'id="docName" data-project-title>{{pageTitle}}<')
        markup = re.sub(r"\{\{(\w+)\}\}", lambda m: html.escape(labels[m[1]]), markup)
        page = markup + config + script
        return page.encode("utf-8")

    def static_path(self, path):
        # Validate before joining. Windows also accepts backslashes, drive paths and streams.
        name = unquote(path).removeprefix("/")
        if any(c in name for c in ("\\", ":", "\x00")) or ".." in name.split("/") or name.startswith("/"):
            raise ValueError("invalid static path")
        for root in dict.fromkeys((self.root, self.image_root)):
            file = (root / name).resolve()
            if not file.is_relative_to(root):
                raise ValueError("outside project")
            if file.exists():
                return file
        raise FileNotFoundError


NO_BASELINE = "no review baseline (start serve.py with --baseline FILE)"


IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif", ".bmp", ".ico"}


def file_version(info):
    return f"{info.st_mtime_ns:x}-{info.st_size:x}"


class H(SimpleHTTPRequestHandler):
    def select_project(self, path):
        self.project = self.server.project
        self.mounts = ("/",)
        return path

    def _html(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def translate_path(self, path):
        # SimpleHTTPRequestHandler calls this only after static_path has checked containment.
        return str(self.static_file)

    def redirect_directory(self, path):
        # Relative redirects also work when a proxy removes the public mount.
        target = path.rsplit("/", 1)[-1] + "/"
        query = urlsplit(self.path).query
        self.send_response(301)
        self.send_header("Location", target + ("?" + query if query else ""))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def static(self, path):
        try:
            self.static_file = self.project.static_path(path)
            if self.static_file.is_dir():
                if not path.endswith("/"):
                    return self.redirect_directory(path)
                for index in ("index.html", "index.htm"):
                    if (self.static_file / index).exists():
                        self.project.static_path(path.rstrip("/") + "/" + index)
        except (ValueError, OSError):
            return self.send_error(404)
        if self.command == "HEAD":
            return super().do_HEAD()
        return super().do_GET()

    def _json(self, code, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        cache = "private, max-age=31536000, immutable" if getattr(self, "immutable_image", False) else "no-store"
        self.send_header("Cache-Control", cache)
        self.immutable_image = False
        super().end_headers()

    def image_path(self, path):
        candidate = self.project.static_path(path)
        if candidate.suffix.lower() in IMAGE_TYPES and candidate.is_file():
            return candidate
        return None

    def do_HEAD(self):
        path = self.select_project(urlsplit(self.path).path)
        if path in ("/", "/editor.html"):
            return self._html(self.project.page())
        if path is not None:
            return self.static(path)

    def do_GET(self):
        route = urlsplit(self.path)
        path = self.select_project(route.path)
        if path is None:
            return
        p = self.project
        if path == "/api/image-meta":
            versions = {}
            for name in dict.fromkeys(parse_qs(route.query).get("path", [])):
                try:
                    mount = next((m for m in self.mounts if name.startswith(m)), None)
                    if mount:
                        image = self.image_path("/" + name[len(mount):])
                    else:
                        image = self.image_path(name) if not name.startswith("/") else None
                    versions[name] = file_version(image.stat()) if image else None
                except (OSError, ValueError):
                    versions[name] = None
            return self._json(200, versions)
        requested_version = parse_qs(route.query).get("v", [None])[0]
        if requested_version and Path(path).suffix.lower() in IMAGE_TYPES:
            try:
                image = self.image_path(path)
            except (OSError, ValueError):
                image = None
            if image:
                try:
                    stream = image.open("rb")
                except FileNotFoundError:
                    return self.send_error(404)
                with stream:
                    info = os.fstat(stream.fileno())
                    self.immutable_image = requested_version == file_version(info)
                    self.send_response(200)
                    self.send_header("Content-Type", self.guess_type(str(image)))
                    self.send_header("Content-Length", str(info.st_size))
                    self.send_header("Last-Modified", self.date_time_string(info.st_mtime))
                    self.end_headers()
                    self.copyfile(stream, self.wfile)
                return
        if path in ("/", "/editor.html"):
            return self._html(p.page())
        if path == "/api/load":
            try:
                with p.lock, p.tex.open(encoding="utf-8") as source:
                    return self._json(200, {"text": source.read(), "name": p.tex.name,
                                            "version": str(os.fstat(source.fileno()).st_mtime_ns)})
            except FileNotFoundError:
                return self._json(404, {"error": "manuscript not found"})
        if path == "/api/bbl":
            try:
                with p.bbl_path().open(encoding="utf-8-sig") as source:
                    return self._json(200, {"text": source.read(),
                                            "version": file_version(os.fstat(source.fileno()))})
            except FileNotFoundError:
                return self._json(404, {"error": "bibliography not found"})
            except (OSError, UnicodeError):
                return self._json(500, {"error": "could not read bibliography"})
        if path == "/api/version":
            versions = {"version": p.version()}
            try:
                versions["bbl"] = file_version(p.bbl_path().stat())
            except OSError:
                pass
            return self._json(200, versions)
        if path in ("/api/review/baseline", "/api/review/state"):
            try:
                text, digest = p.read_baseline()
            except FileNotFoundError:
                return self._json(404, {"error": NO_BASELINE})
            if path.endswith("/baseline"):
                return self._json(200, {"text": text, "sha256": digest})
            return self._json(200, {"baseline": digest, "kept": sorted(p.kept_changes(digest))})
        return self.static(path)

    def do_POST(self):
        path = self.select_project(urlsplit(self.path).path)
        if path is None:
            return
        p = self.project
        if path not in ("/api/save", "/api/review/state"):
            return self._json(404, {"error": "not found"})
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if ((p.allowed_hosts and host.lower() not in p.allowed_hosts)
                or (origin and origin.lower() not in {f"http://{host.lower()}", f"https://{host.lower()}"})):
            return self._json(403, {"error": "cross-origin save refused"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        except (ValueError, UnicodeError):
            return self._json(400, {"error": "invalid JSON"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "invalid request"})
        with p.lock:
            if path == "/api/review/state":
                return self.keep_change(body)
            if not isinstance(body.get("text"), str):
                return self._json(400, {"error": "missing text"})
            if not body.get("force") and body.get("base") != p.version():
                return self._json(409, {"error": "changed on disk", "version": p.version()})
            p.backup()
            atomic_text(p.tex, body["text"])
            return self._json(200, {"version": p.version()})

    def keep_change(self, body):
        p = self.project
        try:
            _, digest = p.read_baseline()
        except FileNotFoundError:
            return self._json(404, {"error": NO_BASELINE})
        if body.get("baseline") != digest:
            return self._json(409, {"error": "the review baseline changed, reload the page"})
        change = body.get("keep")
        if not isinstance(change, str) or not change or len(change) > 80:
            return self._json(400, {"error": "missing change id"})
        kept = p.kept_changes(digest)
        kept.add(change)
        state = {"baseline": digest, "kept": sorted(kept)}
        p.state.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(p.state, json.dumps(state, indent=2) + "\n")
        return self._json(200, state)

    def log_message(self, fmt, *args):
        if "/api/version" not in (str(args[0]) if args else ""):
            super().log_message(fmt, *args)


def main():
    env = os.environ.get
    ap = argparse.ArgumentParser(description="Split-view LaTeX web editor (local server).")
    ap.add_argument("tex", nargs="?", default=env("TEX_FILE", str(HERE / "example" / "manuscript.tex")),
                    help="the .tex file to edit (env TEX_FILE; default: example/manuscript.tex)")
    ap.add_argument("--lang", choices=UI_STRINGS, default=env("LANG_UI", "en"),
                    help="editor language (env LANG_UI; default: en)")
    ap.add_argument("--port", type=int, default=int(env("PORT", "8765")), help="port (env PORT; default 8765)")
    ap.add_argument("--backups", default=env("BACKUP_DIR"),
                    help="backup folder (env BACKUP_DIR; default: <tex folder>/backups)")
    ap.add_argument("--bbl", default=env("BBL_FILE"),
                    help="compiled bibliography (env BBL_FILE; default: .bbl alongside the .tex)")
    ap.add_argument("--baseline", default=env("REVIEW_BASELINE"),
                    help="baseline .tex for review mode (env REVIEW_BASELINE; default: none)")
    ap.add_argument("--state", default=env("REVIEW_STATE"),
                    help="JSON file for kept review changes (env REVIEW_STATE; "
                         "default: <baseline name>.review_state.json next to the baseline)")
    args = ap.parse_args()

    if args.lang not in UI_STRINGS:
        ap.error("LANG_UI must be en or zh")
    project = Project(args.tex, backup_dir=args.backups, review_baseline=args.baseline,
                      review_state=args.state, lang=args.lang, bbl=args.bbl)
    if not project.tex.is_file():
        sys.exit("serve.py: no such file: %s" % project.tex)
    if project.baseline and not project.baseline.is_file():
        sys.exit("serve.py: no such baseline file: %s" % project.baseline)
    project.backup(force=True)
    print("Editing %s" % project.tex, flush=True)
    if project.baseline:
        print("Review baseline %s" % project.baseline, flush=True)
    print("Editor: http://127.0.0.1:%d/" % args.port, flush=True)
    try:
        with ThreadingHTTPServer(("127.0.0.1", args.port), H) as server:
            server.project = project
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
