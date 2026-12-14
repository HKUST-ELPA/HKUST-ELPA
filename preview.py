#!/usr/bin/env python3
"""Build, verify and serve the complete website locally (Python 3.10+)."""
import argparse
import csv
import errno
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from threading import Event, RLock, Thread
import time
from typing import NamedTuple
import unicodedata
from urllib.parse import urlsplit

from scripts import site_build

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "_site"
SITE_NAME = "HKUST-ELPA"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DIAGNOSTIC_TIMEOUT = 3
SERVING_LOCK = RLock()
GREEN, RED, YELLOW, DIM, CYAN = "32", "31", "33", "2", "36"
ANSI_READY = None


class PortOccupant(NamedTuple):
    pid: int | None
    name: str | None = None
    command_line: str = ""
    cwd: str | None = None


class PreviewServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"


class PreviewHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        with SERVING_LOCK:
            super().do_GET()

    def do_HEAD(self):
        with SERVING_LOCK:
            super().do_HEAD()

    def log_request(self, code="-", size="-"):
        # Successful page loads are noise while previewing; failures still name the path.
        if isinstance(code, int) and code >= 400:
            super().log_request(code, size)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        if urlsplit(self.path).path == "/submission-config.js":
            content = b"window.ELPA_SUBMISSION_CONFIG={localPreview:true};\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            return io.BytesIO(content)
        # Always serve the current build, including clients with old cached files.
        if "If-Modified-Since" in self.headers:
            del self.headers["If-Modified-Since"]
        return super().send_head()


def enable_windows_ansi():
    """Enable VT sequences on classic Windows consoles; modern terminals already accept them."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.c_uint32()
        handle = kernel32.GetStdHandle(-11)
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError, ValueError):
        return False


def color_enabled():
    global ANSI_READY
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb" or not sys.stdout.isatty():
        return False
    if ANSI_READY is None:
        ANSI_READY = enable_windows_ansi()
    return ANSI_READY


def paint(text, code):
    return f"\033[{code}m{text}\033[0m" if color_enabled() else text


def mark(preferred, fallback):
    """Use the typographic glyph only when the console encoding can print it."""
    try:
        preferred.encode(sys.stdout.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return fallback
    return preferred


class Progress:
    """Show build progress on interactive terminals."""

    FRAMES = "|/-\\"
    INTERVAL = 0.12

    def __init__(self, label="Building"):
        self.label = label
        self.active = sys.stdout.isatty()
        self.stopping = Event()
        self.frames = itertools.cycle(self.FRAMES)
        self.worker = None

    def __enter__(self):
        if self.active:
            self.worker = Thread(target=self.spin, daemon=True)
            self.worker.start()
        return self

    def __exit__(self, *error):
        self.stopping.set()
        if self.worker:
            self.worker.join(timeout=1)
            width = sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in self.label)
            sys.stdout.write("\r" + " " * (width + 4) + "\r")
            sys.stdout.flush()
        return False

    def spin(self):
        while not self.stopping.is_set():
            sys.stdout.write(f"\r  {next(self.frames)} {self.label}")
            sys.stdout.flush()
            self.stopping.wait(self.INTERVAL)


def build(options=None, destination=None):
    """Build in isolation and replace the artifact only after successful validation."""
    destination = (destination or SITE).resolve()
    generated = SITE.resolve()
    if destination == ROOT.resolve() or destination in ROOT.resolve().parents or (
            ROOT.resolve() in destination.parents and destination != generated and
            generated not in destination.parents):
        raise ValueError("Refusing to replace source files")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".preview-", dir=destination.parent) as directory:
        candidate = Path(directory)
        staged = candidate / "site"
        summary = site_build.build(ROOT, staged, options or argparse.Namespace())
        from scripts.asset_urls import version_assets
        from scripts.site_verify import verify
        for page in staged.rglob("*.html"):
            page.write_text(version_assets(page.read_text(encoding="utf-8"), staged), encoding="utf-8")
        verify(staged)
        (staged / ".nojekyll").touch()
        with SERVING_LOCK:
            previous = candidate / "previous"
            if destination.exists():
                if not destination.is_dir():
                    raise ValueError(f"Output is not a directory: {destination}")
                destination.rename(previous)
            try:
                staged.rename(destination)
            except OSError:
                if previous.exists():
                    previous.rename(destination)
                raise
        return summary


def source_state():
    files = [ROOT / name for name in ("preview.py", *site_build.SOURCE_FILES)]
    for folder in ("assets", "scripts", *site_build.SOURCE_DIRS):
        files.extend((ROOT / folder).rglob("*"))
    state = {}
    for path in files:
        if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
            continue
        try:
            if path.is_file():
                stat = path.stat()
                state[path] = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            pass  # Editors may replace a file while it is being scanned.
    return state


def rebuild(initial=False, options=None, destination=None):
    """Report initial counts or a short update; return False on a failed build."""
    try:
        with Progress(mark("正在生成预览 / Building preview…", "Building preview...")):
            parts, notes = build(options, destination)
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        print(paint(f"{mark('✗', 'x')} 生成失败 / Build failed: {error}", RED), flush=True)
        print(paint("  保留上次预览，修正文件并保存后重试。 / Previous preview kept; fix the source and save to retry.", DIM), flush=True)
        return False
    separator = mark(" · ", " - ")
    details = separator.join(parts)
    message = "生成完成 / Build complete" if initial else "网站已更新，请刷新浏览器。 / Updated. Refresh your browser."
    print(paint(f"{mark('✓', 'OK')} {message}", GREEN), flush=True)
    if initial and details:
        print(paint(f"  {details}", DIM), flush=True)
    for note in notes:
        print(paint(f"  {note}", DIM), flush=True)
    return True


def watch(previous, options=None):
    pending = False
    while True:
        time.sleep(0.5)
        current = source_state()
        if current != previous:
            previous = current
            pending = True
        elif pending:
            pending = False
            rebuild(options=options)


def is_port_in_use_error(error):
    return (
        getattr(error, "errno", None) == errno.EADDRINUSE
        or getattr(error, "winerror", None) == 10048
    )


def _path_parts(path_text):
    raw = [part for part in re.split(r"[\\/]+", path_text.strip()) if part and part != "."]
    if raw and len(raw[0]) == 2 and raw[0][1] == ":":
        raw = raw[1:]
    parts = []
    for part in raw:
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return parts


def _site_from_dir_parts(parts):
    if not parts:
        return None
    lowered = [part.lower() for part in parts]
    for index, part in enumerate(lowered):
        if part == ".worktrees" and index > 0:
            return parts[index - 1]
    for index in range(len(lowered) - 2):
        if lowered[index] == "orca" and lowered[index + 1] == "workspaces" and index + 2 < len(parts):
            return parts[index + 2]
    for part in reversed(parts):
        if part.lower() == SITE_NAME.lower():
            return SITE_NAME
    return parts[-1]


def extract_preview_site(command_line, cwd=None):
    if not command_line:
        return None
    try:
        tokens = shlex.split(command_line, posix=False)
    except ValueError:
        tokens = command_line.split()
    for raw_token in tokens:
        token = raw_token.strip("\"'")
        parts = _path_parts(token)
        if not parts or parts[-1].lower() != "preview.py":
            continue
        dir_parts = parts[:-1]
        if not dir_parts and cwd:
            dir_parts = _path_parts(cwd)
        return _site_from_dir_parts(dir_parts)
    return None


def format_port_occupied(port, occupant):
    if not occupant or not occupant.pid:
        return f"端口 {port} 已被占用（无法识别占用进程）"
    proc_name = (occupant.name or "").strip()
    site = extract_preview_site(occupant.command_line, occupant.cwd)
    if site and proc_name:
        return f"端口 {port} 已被占用：{site} 本地预览（{proc_name}，PID {occupant.pid}）"
    if site:
        return f"端口 {port} 已被占用：{site} 本地预览（PID {occupant.pid}）"
    if proc_name:
        return f"端口 {port} 已被占用：{proc_name}（PID {occupant.pid}）"
    return f"端口 {port} 已被占用（无法识别占用进程）"


def parse_netstat_pid(output, port):
    target_suffix = f":{port}"
    fallback_pid = None
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local_addr, state, pid_text = parts[1], parts[3], parts[4]
        if state.upper() not in ("LISTENING", "侦听"):
            continue
        if not local_addr.endswith(target_suffix):
            continue
        host = local_addr[:-len(target_suffix)]
        if host not in (HOST, "0.0.0.0", "[::1]", "[::]"):
            continue
        if not pid_text.isdigit():
            continue
        pid = int(pid_text)
        if pid <= 0:
            continue
        if host == HOST:
            return pid
        if fallback_pid is None:
            fallback_pid = pid
    return fallback_pid


def _run_diagnostic(command, timeout=DIAGNOSTIC_TIMEOUT, encoding=None):
    kwargs = {
        "capture_output": True,
        "text": True,
        "errors": "replace",
        "timeout": timeout,
        "check": False,
    }
    if encoding:
        kwargs["encoding"] = encoding
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creationflags:
        kwargs["creationflags"] = creationflags
    try:
        return subprocess.run(command, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None


def _inspect_port_occupant_windows(port):
    netstat = _run_diagnostic(["netstat", "-ano", "-p", "tcp"])
    if not netstat or netstat.returncode != 0:
        return None
    pid = parse_netstat_pid(netstat.stdout, port)
    if not pid:
        return None
    ps_script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        f"Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' "
        "| Select-Object Name,CommandLine | ConvertTo-Json -Compress"
    )
    ps = _run_diagnostic(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        timeout=DIAGNOSTIC_TIMEOUT + 2,
        encoding="utf-8",
    )
    if ps and ps.returncode == 0 and ps.stdout.strip():
        try:
            data = json.loads(ps.stdout)
            if isinstance(data, list):
                data = data[0] if data else None
            if isinstance(data, dict):
                name = (data.get("Name") or "").strip()
                command_line = (data.get("CommandLine") or "").strip()
                if name:
                    return PortOccupant(pid=pid, name=os.path.basename(name), command_line=command_line)
        except (ValueError, TypeError):
            pass
    tasklist = _run_diagnostic(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"])
    if tasklist and tasklist.returncode == 0:
        for row in csv.reader(io.StringIO(tasklist.stdout)):
            if len(row) >= 2 and row[1].strip() == str(pid):
                name = row[0].strip()
                if name:
                    return PortOccupant(pid=pid, name=os.path.basename(name))
    return PortOccupant(pid=pid)


def _inspect_port_occupant_posix(port):
    lsof = _run_diagnostic(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"])
    if not lsof or lsof.returncode != 0:
        return None
    pid = None
    for line in lsof.stdout.splitlines():
        token = line.strip()
        if token.isdigit() and int(token) > 0:
            pid = int(token)
            break
    if not pid:
        return None
    comm = _run_diagnostic(["ps", "-p", str(pid), "-o", "comm="])
    args = _run_diagnostic(["ps", "-p", str(pid), "-o", "args="])
    name = os.path.basename(comm.stdout.strip()) if comm and comm.returncode == 0 and comm.stdout.strip() else None
    command_line = args.stdout.strip() if args and args.returncode == 0 else ""
    cwd = None
    if command_line and "preview.py" in command_line.lower():
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd_res = _run_diagnostic(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
            if cwd_res and cwd_res.returncode == 0:
                for line in cwd_res.stdout.splitlines():
                    if line.startswith("n") and len(line) > 1:
                        cwd = line[1:]
                        break
    return PortOccupant(pid=pid, name=name, command_line=command_line, cwd=cwd)


def inspect_port_occupant(port):
    if sys.platform == "win32":
        return _inspect_port_occupant_windows(port)
    return _inspect_port_occupant_posix(port)


def bind_preview_server(requested_port, handler):
    if requested_port is None:
        try:
            return PreviewServer((HOST, DEFAULT_PORT), handler), None
        except OSError as error:
            if not is_port_in_use_error(error):
                raise
            occupied = format_port_occupied(DEFAULT_PORT, inspect_port_occupant(DEFAULT_PORT))
            return PreviewServer((HOST, 0), handler), occupied
    return PreviewServer((HOST, requested_port), handler), None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--build-only", action="store_true", help="Build and verify without starting a server")
    parser.add_argument("--output", type=Path, default=SITE, help="Build destination (build-only)")
    if hasattr(site_build, "configure_parser"):
        site_build.configure_parser(parser)
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.exit(1, "Python 3.10+ is required. On Windows, try: py -3 preview.py\n")
    if args.build_only:
        if not rebuild(initial=True, options=args, destination=args.output):
            sys.exit(1)
        return
    if args.output.resolve() != SITE.resolve():
        parser.error("--output requires --build-only")
    if args.port is not None and not (0 <= args.port <= 65535):
        parser.error("--port must be between 0 and 65535")
    handler = partial(PreviewHandler, directory=str(SITE))
    try:
        server, occupied_notice = bind_preview_server(args.port, handler)
    except OSError as error:
        if args.port is not None and args.port > 0 and is_port_in_use_error(error):
            occupied = format_port_occupied(args.port, inspect_port_occupant(args.port))
            parser.exit(1, f"{occupied}\n请停止占用进程，或改用其他 --port。\n")
        target_port = DEFAULT_PORT if args.port is None else args.port
        parser.exit(1, f"Cannot use port {target_port}: {error}. Stop the existing preview or use --port.\n")
    with server:
        actual_port = server.server_address[1]
        url = f"http://{HOST}:{actual_port}/"
        previous = source_state()
        if not rebuild(initial=True, options=args, destination=args.output) and not (SITE / "index.html").is_file():
            return 1
        if occupied_notice:
            print(paint(occupied_notice, YELLOW), flush=True)
            print(paint(f"{SITE_NAME} 已切换到 {url}", CYAN), flush=True)
        else:
            print(paint(f"{mark('→', '->')} {SITE_NAME} {url}", CYAN), flush=True)
        print(paint("  保存文件后自动生成，浏览器需手动刷新。 / Saving rebuilds the site; refresh the browser manually.", DIM), flush=True)
        print(paint("  按 Ctrl+C 停止。 / Press Ctrl+C to stop.", DIM), flush=True)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            watch(previous, args)
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        sys.exit(130)
