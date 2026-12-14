"""Offline checks for preview source watching and recovery."""
import contextlib
import errno
import importlib.util
import io
from functools import partial
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
import subprocess
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("preview", Path(__file__).resolve().parents[1] / "preview.py")
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


class PreviewTests(unittest.TestCase):
    def test_local_preview_disables_public_submission_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "submission-config.js").write_text("window.ELPA_SUBMISSION_CONFIG={apiEndpoint:'production'};")
            server = preview.PreviewServer(("127.0.0.1", 0), partial(preview.PreviewHandler, directory=directory))
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                connection = HTTPConnection("127.0.0.1", server.server_port)
                connection.request("GET", "/submission-config.js?v=1")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"window.ELPA_SUBMISSION_CONFIG={localPreview:true};\n")
                connection.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def preview_root(self, root):
        for name in ("assets", "scripts", "_site"):
            (root / name).mkdir(parents=True)
        (root / "index.html").write_text("source")
        (root / "robots.txt").write_text("robots")
        (root / "_site/index.html").write_text("last good build")

    def test_hosts_publish_the_same_portable_static_build(self):
        root = Path(__file__).resolve().parents[1]
        self.assertFalse((root / "vercel.json").exists())
        workflows = "\n".join(path.read_text(encoding="utf-8") for path in (root / ".github/workflows").glob("*.yml"))
        self.assertIn("python preview.py --build-only", workflows)
        self.assertIn("_site/ published/", workflows)
        self.assertIn("Path('_site/vercel.json')", workflows)

    def test_build_only_does_not_bind_preview_port(self):
        with patch.object(preview.sys, "argv", ["preview.py", "--build-only"]), \
                patch.object(preview, "rebuild", return_value=True) as rebuild, \
                patch.object(preview, "PreviewServer") as server:
            preview.main()
        self.assertTrue(rebuild.call_args.kwargs["initial"])
        self.assertTrue(rebuild.call_args.kwargs["options"].build_only)
        server.assert_not_called()

    def test_startup_failure_can_serve_last_good_site_and_watch_for_fixes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.sys, "argv", ["preview.py", "--port", "0"]), \
                        patch.object(preview, "rebuild", return_value=False), \
                    patch.object(preview, "watch", side_effect=KeyboardInterrupt) as watch, \
                    contextlib.redirect_stdout(io.StringIO()):
                preview.main()
            watch.assert_called_once()
            self.assertEqual((root / "_site/index.html").read_text(), "last good build")

    def test_broken_local_reference_cannot_replace_last_good_site(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            def render(source, staged, options):
                staged.mkdir()
                (staged / "index.html").write_text('<a href="missing.html">Broken</a>')
                return ([], [])
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.site_build, "build", side_effect=render):
                with self.assertRaisesRegex(ValueError, "missing local resource"):
                    preview.build()
            self.assertEqual((root / "_site/index.html").read_text(), "last good build")

    def test_failed_build_keeps_last_good_site(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.site_build, "build", side_effect=ValueError("invalid content")):
                with self.assertRaises(ValueError):
                    preview.build()
            self.assertEqual((root / "_site/index.html").read_text(), "last good build")
            self.assertEqual(list(root.glob(".preview-*")), [])

    def test_publish_waits_for_readers_and_replaces_stale_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            (root / "_site/stale.txt").write_text("old resource")
            ready = Event()
            errors = []

            def assemble(source, staged, options):
                staged.mkdir()
                (staged / "index.html").write_text("new build")
                ready.set()
                return ([], [])

            def build():
                try:
                    preview.build()
                except Exception as error:
                    errors.append(error)

            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.site_build, "build", side_effect=assemble):
                worker = Thread(target=build)
                try:
                    with preview.SERVING_LOCK:
                        worker.start()
                        self.assertTrue(ready.wait(2))
                        self.assertEqual((root / "_site/index.html").read_text(), "last good build")
                finally:
                    worker.join(3)
                self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual((root / "_site/index.html").read_text(), "new build")
            self.assertFalse((root / "_site/stale.txt").exists())
            self.assertEqual(list(root.glob(".preview-*")), [])

    def test_successful_requests_are_not_logged_but_failures_are(self):
        handler = object.__new__(preview.PreviewHandler)
        with patch.object(preview.SimpleHTTPRequestHandler, "log_request") as logged:
            handler.log_request(200, "-")
            handler.log_request(304, "-")
            handler.log_request("-", "-")
            logged.assert_not_called()
            handler.log_request(404, "-")
            handler.log_request(HTTPStatus.NOT_FOUND, "-")
            handler.log_request(500, "-")
        self.assertEqual([call.args[0] for call in logged.call_args_list],
                         [404, HTTPStatus.NOT_FOUND, 500])

    def test_source_changes_include_additions_deletions_but_not_outputs(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(preview, "ROOT", Path(directory)), \
                patch.object(preview.site_build, "SOURCE_FILES", ("robots.txt",)), \
                patch.object(preview.site_build, "SOURCE_DIRS", ("content",)):
            root = Path(directory)
            for folder in ("content", "assets", "scripts", "_site", "output", ".venv", ".git"):
                (root / folder).mkdir(parents=True, exist_ok=True)
            (root / "index.html").write_text("home")
            original = preview.source_state()
            for filename in ("_site/index.html", "output/index.html", "sitemap.xml", ".git/config", ".venv/test.py"):
                (root / filename).write_text("generated")
            self.assertEqual(preview.source_state(), original)
            for filename in ("content/new.md", "content/image.png", "assets/css/style.css", "scripts/build.py", "robots.txt"):
                file = root / filename
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("source")
                added = preview.source_state()
                self.assertIn(file, added)
                file.write_text("changed source")
                self.assertNotEqual(preview.source_state(), added)
                file.unlink()
                self.assertEqual(preview.source_state(), original)

    def test_consecutive_saves_are_combined_and_changes_during_build_are_seen(self):
        states = [{"file": 1}, {"file": 2}, {"file": 2}, {"file": 3}, {"file": 3}]
        with patch.object(preview, "source_state", side_effect=states), \
                patch.object(preview.time, "sleep", side_effect=[None] * 5 + [KeyboardInterrupt]), \
                patch.object(preview, "rebuild") as rebuild:
            with self.assertRaises(KeyboardInterrupt):
                preview.watch({})
        self.assertEqual(rebuild.call_count, 2)

    def test_failed_build_does_not_stop_next_rebuild(self):
        with patch.object(preview, "source_state", side_effect=[{1: 1}, {1: 1}, {1: 2}, {1: 2}]), \
                patch.object(preview.time, "sleep", side_effect=[None] * 4 + [KeyboardInterrupt]), \
                patch.object(preview, "build", side_effect=[subprocess.CalledProcessError(1, "build"), (["2 articles"], [])]) as build, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(KeyboardInterrupt):
                preview.watch({})
        self.assertEqual(build.call_count, 2)
        self.assertIn("Build failed", output.getvalue())
        self.assertIn("网站已更新", output.getvalue())
        self.assertNotIn("2 articles", output.getvalue())
        self.assertIn("Refresh your browser", output.getvalue())

    def test_http_refresh_does_not_reuse_stale_bytes(self):
        import http.client
        import os
        from functools import partial
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "index.html"
            page.write_bytes(b"old")
            original = page.stat()
            server = preview.PreviewServer(("127.0.0.1", 0), partial(preview.PreviewHandler, directory=directory))
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            try:
                with contextlib.redirect_stderr(io.StringIO()) as log:
                    connection.request("GET", "/index.html")
                    response = connection.getresponse()
                    modified = response.getheader("Last-Modified")
                    self.assertEqual(response.read(), b"old")
                    self.assertEqual(log.getvalue(), "")
                    page.write_bytes(b"new")
                    os.utime(page, ns=(original.st_atime_ns, original.st_mtime_ns))
                    for method in ("GET", "HEAD"):
                        connection.request(method, "/index.html", headers={"If-Modified-Since": modified})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        self.assertEqual(response.read(), b"new" if method == "GET" else b"")
                    connection.request("GET", "/missing.html")
                    response = connection.getresponse()
                    self.assertEqual(response.status, 404)
                    response.read()
                    self.assertIn("/missing.html", log.getvalue())
            finally:
                connection.close()
                server.shutdown()
                worker.join()
                server.server_close()

    def test_failed_publication_restores_previous_site(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            def render(source, staged, options):
                staged.mkdir()
                (staged / "index.html").write_text("new")
                return ([], [])
            rename = Path.rename
            def fail_staged(path, destination):
                if path.name == "site":
                    raise OSError("publication failed")
                return rename(path, destination)
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.site_build, "build", side_effect=render), \
                    patch.object(Path, "rename", fail_staged):
                with self.assertRaises(OSError):
                    preview.build()
            self.assertEqual((root / "_site/index.html").read_text(), "last good build")

    def test_build_refuses_source_and_ancestor_destinations(self):
        with patch.object(preview.site_build, "build") as render:
            for path in (preview.ROOT, preview.ROOT.parent, preview.ROOT / "assets"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    preview.build(destination=path)
            render.assert_not_called()

    def test_colors_are_omitted_when_output_is_not_a_terminal(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(preview.paint("ok", preview.GREEN), "ok")

    def test_colors_wrap_text_when_the_terminal_supports_them(self):
        with patch.object(preview, "color_enabled", return_value=True):
            self.assertEqual(preview.paint("ok", preview.GREEN), "\033[32mok\033[0m")

    def test_progress_line_is_silent_when_output_is_redirected(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with preview.Progress("Building preview..."):
                time.sleep(0.05)
        self.assertEqual(output.getvalue(), "")

    def test_progress_line_animates_and_clears_on_a_terminal(self):
        class Terminal:
            def __init__(self):
                self.text = ""

            def isatty(self):
                return True

            def write(self, text):
                self.text += text

            def flush(self):
                pass

        terminal = Terminal()
        with patch.object(preview.sys, "stdout", terminal):
            with preview.Progress("Building preview..."):
                time.sleep(0.3)
        self.assertIn("Building preview...", terminal.text)
        frames = [part for part in terminal.text.split("\r") if part.strip()]
        self.assertTrue(all(part.endswith(" Building preview...") for part in frames))
        self.assertGreaterEqual(len(frames), 2)
        erased = terminal.text.split("\r")[-2]  # Spaces overwrite the finished spinner line.
        self.assertEqual(erased, " " * (len("Building preview...") + 4))

    def test_glyphs_fall_back_when_the_console_encoding_cannot_print_them(self):
        class Console:
            def __init__(self, encoding):
                self.encoding = encoding

        def mark(encoding, preferred, fallback):
            with patch.object(preview.sys, "stdout", Console(encoding)):
                return preview.mark(preferred, fallback)

        self.assertEqual(mark("gbk", "✓", "OK"), "OK")
        self.assertEqual(mark("gbk", "✗", "x"), "x")
        self.assertEqual(mark("gbk", "→", "->"), "→")  # GBK can print arrows and middle dots.
        self.assertEqual(mark("ascii", "→", "->"), "->")
        self.assertEqual(mark("ascii", "·", "-"), "-")
        self.assertEqual(mark("utf-8", "✓", "OK"), "✓")
        self.assertEqual(mark(None, "✓", "OK"), "OK")

    def _fake_server(self, port):
        class FakeServer:
            server_address = ("127.0.0.1", port)
            def __enter__(self): return self
            def __exit__(self, *error): return False
            def serve_forever(self): pass
            def shutdown(self): pass
        return FakeServer()

    def test_default_port_binds_8765_when_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.sys, "argv", ["preview.py"]), \
                    patch.object(preview, "PreviewServer", return_value=self._fake_server(8765)) as server, \
                    patch.object(preview, "inspect_port_occupant") as inspect_port, \
                    patch.object(preview, "rebuild", return_value=True), \
                    patch.object(preview, "watch", side_effect=KeyboardInterrupt), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                preview.main()
            self.assertEqual(server.call_args.args[0], ("127.0.0.1", 8765))
            inspect_port.assert_not_called()
            self.assertIn(f"{preview.SITE_NAME} http://127.0.0.1:8765/", output.getvalue())

    def test_default_port_occupied_falls_back_to_ephemeral_port(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            occupant = {"pid": 4321, "name": "python.exe", "cmdline": r"python.exe E:\GitHub\HKUST-UEM\preview.py"}
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.sys, "argv", ["preview.py"]), \
                    patch.object(preview, "PreviewServer", side_effect=[OSError(errno.EADDRINUSE, "in use"), self._fake_server(51234)]) as server, \
                    patch.object(preview, "inspect_port_occupant", return_value=occupant) as inspect_port, \
                    patch.object(preview, "rebuild", return_value=True), \
                    patch.object(preview, "watch", side_effect=KeyboardInterrupt), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                preview.main()
            self.assertEqual([call.args[0] for call in server.call_args_list], [("127.0.0.1", 8765), ("127.0.0.1", 0)])
            inspect_port.assert_called_once_with(8765)
            text = output.getvalue()
            self.assertIn("端口 8765 已被占用：HKUST-UEM 本地预览（python.exe，PID 4321）", text)
            self.assertIn(f"{preview.SITE_NAME} 已切换到 http://127.0.0.1:51234/", text)

    def test_explicit_port_occupied_exits_without_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            occupant = {"pid": 2468, "name": "node.exe", "cmdline": "node server.js"}
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.sys, "argv", ["preview.py", "--port", "8765"]), \
                    patch.object(preview, "PreviewServer", side_effect=OSError(errno.EADDRINUSE, "in use")) as server, \
                    patch.object(preview, "inspect_port_occupant", return_value=occupant) as inspect_port, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as exited:
                    preview.main()
            self.assertEqual(exited.exception.code, 1)
            self.assertEqual([call.args[0] for call in server.call_args_list], [("127.0.0.1", 8765)])
            inspect_port.assert_called_once_with(8765)
            self.assertIn("端口 8765 已被占用：node.exe（PID 2468）", stderr.getvalue())

    def test_explicit_port_zero_binds_ephemeral_port_and_prints_actual_url(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.sys, "argv", ["preview.py", "--port", "0"]), \
                    patch.object(preview, "PreviewServer", return_value=self._fake_server(54321)) as server, \
                    patch.object(preview, "inspect_port_occupant") as inspect_port, \
                    patch.object(preview, "rebuild", return_value=True), \
                    patch.object(preview, "watch", side_effect=KeyboardInterrupt), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                preview.main()
            self.assertEqual(server.call_args.args[0], ("127.0.0.1", 0))
            inspect_port.assert_not_called()
            text = output.getvalue()
            self.assertIn(f"{preview.SITE_NAME} http://127.0.0.1:54321/", text)
            self.assertNotIn(":0/", text)

    def test_format_port_in_use(self):
        self.assertEqual(
            preview.format_port_in_use(8765, {"pid": 1234, "name": "python.exe", "cmdline": r"python.exe E:\GitHub\HKUST-UEM\preview.py"}),
            "端口 8765 已被占用：HKUST-UEM 本地预览（python.exe，PID 1234）",
        )
        self.assertEqual(
            preview.format_port_in_use(8765, {"pid": 5678, "name": "node.exe", "cmdline": "node server.js"}),
            "端口 8765 已被占用：node.exe（PID 5678）",
        )
        self.assertEqual(
            preview.format_port_in_use(8765, None),
            "端口 8765 已被占用（无法识别占用进程）",
        )


if __name__ == "__main__":
    unittest.main()
