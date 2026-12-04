#!/usr/bin/env python3
"""Serve a registry of LaTeX projects from one editor process."""
import argparse
import html
import json
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from serve import H, Project, UI_STRINGS, atomic_text

HOME_DIR = Path.home() / ".latex-web-editor"
PID_FILE = HOME_DIR / "hub.pid"
STOP_FILE = HOME_DIR / "hub.stop"
LOG_FILE = HOME_DIR / "hub.log"
SLUG = re.compile(r"[a-z0-9-]+")
PATH_FIELDS = ("tex", "bbl", "image_dir", "backup_dir", "review_baseline", "review_state")


@contextmanager
def file_lock(path, blocking=True):
    """Serialize CLI updates, or hold the detached instance lock until exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            msvcrt.locking(file.fileno(), mode, 1)
        else:
            import fcntl
            mode = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(file, mode)
        yield  # Closing the descriptor releases the OS lock, also on process exit.


def read_registry(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("the registry must be a JSON object keyed by project name")
    return data


def make_project(name, entry):
    if not SLUG.fullmatch(name) or not isinstance(entry, dict):
        raise ValueError(f"invalid project: {name!r}")
    options = dict(entry)
    for key in PATH_FIELDS:
        if key in options and not (isinstance(options[key], str) and Path(options[key]).is_absolute()):
            raise ValueError(f"{name}: {key} must be an absolute path")
    if "tex" not in options:
        raise ValueError(f"{name}: missing tex path")
    for key in ("body_start_markers", "allowed_hosts"):
        if key in options:
            items = options[key]
            if not isinstance(items, list) or not all(isinstance(s, str) and s.strip() for s in items):
                raise ValueError(f"{name}: {key} must be a list of nonempty strings")
            options[key] = [s.strip() for s in items]
    for key in ("title", "extra_css"):
        if key in options and not isinstance(options[key], str):
            raise ValueError(f"{name}: {key} must be a string")
    options.setdefault("backup_dir", Path(options["tex"]).parent / ".work" / "backups")
    try:
        return Project(name=name, **options)
    except TypeError as error:
        raise ValueError(f"{name}: {error}") from error


def projects_from(entries, previous):
    projects = {}
    writable = set()
    baselines = set()
    for name, entry in entries.items():
        old_entry, old = previous.get(name, (None, None))
        project = old if old_entry == entry else make_project(name, entry)
        for path in (project.tex, project.state):
            if path is not None:
                if path in writable:
                    raise ValueError(f"{name}: multiple write targets refer to {path}")
                writable.add(path)
        if project.baseline:
            baselines.add(project.baseline)
        projects[name] = (entry, project)
    if writable & baselines:
        raise ValueError("a review baseline cannot also be a write target")
    return projects


class Registry:
    def __init__(self, path):
        self.path = path
        self.stamp = None
        self.projects = {}
        self.lock = Lock()

    def snapshot(self):
        with self.lock:
            try:
                stat = self.path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            except FileNotFoundError:
                stamp = None
            if stamp != self.stamp:
                entries = read_registry(self.path)
                updated = projects_from(entries, self.projects)
                # Keep ongoing saves serialized across a settings edit or rename.
                by_tex = {p.tex: p for _, p in self.projects.values()}
                for _, project in updated.values():
                    old = by_tex.get(project.tex)
                    if old and project is not old:
                        project.lock = old.lock
                        project.last_backup = old.last_backup
                    elif old is None:
                        project.backup(force=True)
                self.projects, self.stamp = updated, stamp
            return self.projects


class HubHandler(H):
    def select_project(self, path):
        prefix = self.server.prefix
        if prefix and path == prefix:
            self.redirect_directory(path)
            return None
        local = path[len(prefix):] if path.startswith(prefix + "/") else path
        try:
            projects = self.server.registry.snapshot()
        except (OSError, ValueError) as error:
            self.log_error("registry: %s", error)
            self.send_error(503, "Invalid or unreadable project registry")
            return None
        if local == "/" and self.command in ("GET", "HEAD"):
            links = [f'<li><a href="{name}/">{html.escape(p.title or name)}</a></li>'
                     for name, (_, p) in sorted(projects.items())]
            lang = self.server.lang
            heading = UI_STRINGS[lang]["projects"]
            self._html((f'<!doctype html><html lang="{lang}"><meta charset="utf-8"><title>{heading}</title>'
                        f'<h1>{heading}</h1><ul>' + "".join(links) + '</ul></html>').encode())
            return None
        name, slash, tail = local.removeprefix("/").partition("/")
        if name not in projects:
            self.send_error(404, "Unknown project")
            return None
        if not slash:
            self.redirect_directory(path)
            return None
        self.project = projects[name][1]
        self.mounts = (f"{prefix}/{name}/", f"/{name}/")
        return "/" + tail


def change_registry(args):
    path = args.registry
    with file_lock(path.with_name(path.name + ".lock")):
        entries = read_registry(path)
        if args.command == "remove":
            if args.name not in entries:
                raise ValueError(f"unknown project: {args.name}")
            del entries[args.name]
        else:
            entry = {key: str(Path(value).expanduser().resolve()) for key in PATH_FIELDS
                     if (value := getattr(args, key))}
            if not Path(entry["tex"]).is_file():
                raise ValueError(f"no such manuscript: {entry['tex']}")
            for key in ("title", "body_start_markers", "extra_css", "lang"):
                if (value := getattr(args, key)) is not None:
                    entry[key] = value
            entries[args.name] = entry
            projects_from(entries, {})
        atomic_text(path, json.dumps(entries, indent=2, ensure_ascii=False) + "\n")


# The detached child owns an OS lock. Only that child reads its private stop
# request, so a stale PID can never cause an unrelated process to be signalled.
class StopHub(Exception):
    pass


class HubServer(ThreadingHTTPServer):
    instance = None

    def service_actions(self):
        if self.instance and STOP_FILE.exists():
            if STOP_FILE.read_text(encoding="utf-8") == self.instance:
                raise StopHub


def run_server(args):
    prefix = args.prefix.rstrip("/")
    if prefix and not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", prefix):
        raise ValueError("--prefix must be an absolute URL path")
    with HubServer((args.host, args.port), HubHandler) as server:
        server.registry = Registry(args.registry)
        server.registry.snapshot()
        server.lang = args.lang
        server.prefix = prefix
        url = f"http://{args.host}:{server.server_port}{prefix}/"
        print(f"Editor hub: {url}", flush=True)
        if not args.detached:
            server.serve_forever()
            return
        with file_lock(HOME_DIR / "hub.instance.lock", blocking=False):
            server.instance = secrets.token_hex(32)
            record = {"pid": os.getpid(), "instance": server.instance, "url": url}
            atomic_text(PID_FILE, json.dumps(record))
            try:
                server.serve_forever()
            except StopHub:
                pass
            finally:
                STOP_FILE.unlink(missing_ok=True)
                PID_FILE.unlink(missing_ok=True)


def running():
    try:
        with file_lock(HOME_DIR / "hub.instance.lock", blocking=False):
            return None
    except (PermissionError, BlockingIOError):
        try:
            return json.loads(PID_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # The child owns the lock briefly before publishing and after removing its record.
            return None


def manage(args):
    with file_lock(HOME_DIR / "hub.command.lock"):
        record = running()
        if args.command == "stop":
            if record:
                atomic_text(STOP_FILE, record["instance"])
                deadline = time.monotonic() + 10
                while PID_FILE.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                if PID_FILE.exists():
                    raise ValueError("stop timed out")
            print("Stopped")
            return
        if not record and args.command == "start":
            cmd = [sys.executable, str(Path(__file__).resolve()), "--registry", str(args.registry),
                   "serve", "--detached", "--host", args.host, "--port", str(args.port),
                   "--prefix", args.prefix, "--lang", args.lang]
            options = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS}
                       if os.name == "nt" else {"start_new_session": True})
            with LOG_FILE.open("ab") as log:
                child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, **options)
            deadline = time.monotonic() + 10
            while child.poll() is None and time.monotonic() < deadline:
                if PID_FILE.exists():
                    record = running()
                    if record and record["pid"] == child.pid:
                        break
                time.sleep(0.05)
            else:
                if child.poll() is None:
                    child.terminate()
                    child.wait()
                raise ValueError(f"hub failed to start; see {LOG_FILE}")
        if record:
            print(f"Running (PID {record['pid']}) {record['url']}")
        else:
            print("Stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default = os.environ.get("LATEX_EDITOR_REGISTRY", HOME_DIR / "projects.json")
    parser.add_argument("--registry", type=Path, default=Path(default))
    subs = parser.add_subparsers(dest="command", required=True)
    add = subs.add_parser("add", help="register or update a project")
    add.add_argument("name")
    add.add_argument("tex")
    for flag in ("title", "bbl", "image-dir", "backup-dir", "review-baseline", "review-state", "extra-css"):
        add.add_argument("--" + flag)
    add.add_argument("--lang", choices=UI_STRINGS, help="project editor language (default: en)")
    add.add_argument("--body-marker", action="append", dest="body_start_markers")
    subs.add_parser("remove", help="unregister a project").add_argument("name")
    subs.add_parser("list", help="list registered projects")
    for command in ("serve", "start"):
        sub = subs.add_parser(command, help="run in the " + ("foreground" if command == "serve" else "background"))
        sub.add_argument("--host", default="127.0.0.1")
        sub.add_argument("--port", type=int, default=8790)
        sub.add_argument("--lang", choices=UI_STRINGS, default="en", help="index language (default: en)")
        sub.add_argument("--prefix", default="/latexeditor")
        if command == "serve":
            sub.add_argument("--detached", action="store_true", help=argparse.SUPPRESS)
    subs.add_parser("status", help="show detached hub status")
    subs.add_parser("stop", help="stop the detached hub")
    for sub in subs.choices.values():
        sub.add_argument("--registry", type=Path, default=argparse.SUPPRESS, help="path to projects.json")
    args = parser.parse_args()
    args.registry = args.registry.expanduser().resolve()
    try:
        if args.command in ("add", "remove"):
            change_registry(args)
        elif args.command == "list":
            for name, (_, project) in sorted(projects_from(read_registry(args.registry), {}).items()):
                print(f"{name}\t{project.tex}")
        elif args.command == "serve":
            run_server(args)
        else:
            manage(args)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as error:
        parser.exit(1, f"hub.py: {error}\n")


if __name__ == "__main__":
    main()
