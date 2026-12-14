"""Build, question-bank generation, metadata, and static artifact verification tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build import PAGES
from scripts.site_metadata import identity, render, write_discovery
from scripts.verify import verify, verify_metadata


def utf8_env():
    return {**os.environ, "PYTHONIOENCODING": "utf-8"}


class BuildAndVerifyTests(unittest.TestCase):
    def _write_minimal_site(self, root):
        origin = "https://example.org/"
        site_name = "HKUST-ELPA"
        (root / "assets/images").mkdir(parents=True, exist_ok=True)
        (root / "assets/images/hkust-elpa.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        for page in PAGES:
            canonical = f'<link rel="canonical" href="{origin}">' if page == "index" else ""
            base = (
                f'<!doctype html><html><head><title>{page}｜{site_name}</title>'
                f'<meta name="description" content="Description for {page}">'
                f'{canonical}<meta property="og:site_name" content="{site_name}">'
                f'</head><body><main>{page}</main></body></html>'
            )
            (root / f"{page}.html").write_text(render(base, origin, site_name, page), encoding="utf-8")
        write_discovery(root, origin, PAGES)

    def test_shared_metadata_escapes_authored_text(self):
        html = '<head><title>A &amp; B</title><meta name="description" content="A &quot;quote&quot;"></head>'
        rendered = render(html, "https://example.org/", "Example", "guide")
        self.assertIn('content="A &amp; B"', rendered)
        self.assertIn('content="A &quot;quote&quot;"', rendered)
        self.assertIn('href="https://example.org/guide.html"', rendered)
        with self.assertRaises(ValueError):
            identity('<link rel="canonical" href="http://example.org/">')

    def test_build_rejects_broken_discovery_contracts(self):
        mutations = (
            ("guide.html", "https://example.org/guide.html", "https://other.example/"),
            ("guide.html", 'content="website"', 'content=""'),
            ("sitemap.xml", "guide.html", "missing.html"),
            ("robots.txt", "sitemap.xml", "missing.xml"),
        )
        for filename, before, after in mutations:
            with self.subTest(filename=filename, before=before), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self._write_minimal_site(root)
                verify_metadata(root, PAGES)
                path = root / filename
                path.write_text(path.read_text(encoding="utf-8").replace(before, after), encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify_metadata(root, PAGES)

    def test_question_data_builder_outputs_js_and_rejects_missing_historical_ids(self):
        bank_root = ROOT / "question-bank"
        builder = ROOT / "scripts/build-question-data.py"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            res = subprocess.run([sys.executable, str(builder), "--input", str(bank_root), "--output", str(output)],
                                 capture_output=True, encoding="utf-8", env=utf8_env())
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(sorted(p.name for p in output.iterdir()),
                             ["advice.js", "appearances.js", "questions.js", "taxonomy.js"])

            bad_src = Path(directory) / "bad-source"
            bad_out = Path(directory) / "bad-output"
            bad_src.mkdir()
            for name in ("questions", "appearances", "advice", "taxonomy"):
                shutil.copy2(bank_root / f"{name}.json", bad_src / f"{name}.json")
            q_file = bad_src / "questions.json"
            data = json.loads(q_file.read_text(encoding="utf-8"))
            data["historicalQuestionIds"].append("GZ-R-9999")
            q_file.write_text(json.dumps(data), encoding="utf-8")

            bad_res = subprocess.run([sys.executable, str(builder), "--input", str(bad_src), "--output", str(bad_out)],
                                     capture_output=True, encoding="utf-8", env=utf8_env())
            self.assertNotEqual(bad_res.returncode, 0)
            self.assertIn("missing historical IDs", bad_res.stderr)
            self.assertFalse(bad_out.exists())

    def test_portable_site_build_is_verified_deterministic_and_protects_source(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "site"
            cmd = [sys.executable, str(ROOT / "preview.py"), "--build-only", "--output", str(dest)]
            first = subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding="utf-8", env=utf8_env())
            self.assertEqual(first.returncode, 0, first.stderr)
            for page in PAGES:
                self.assertTrue((dest / f"{page}.html").is_file(), f"Missing {page}.html")
            for asset in ("submission-config.js", "elpa_data.json", "assets/js/practice.js",
                          "assets/js/question-bank-queries.js", "assets/css/site.css",
                          "question-bank/questions.js", "pagefind/pagefind.js"):
                self.assertTrue((dest / asset).is_file(), f"Missing {asset}")
            self.assertFalse((dest / "question-bank/questions.json").exists())
            self.assertGreater(verify(dest), len(PAGES))
            verify_metadata(dest, PAGES)

            before = (dest / "question-bank/questions.js").read_text(encoding="utf-8")
            second = subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding="utf-8", env=utf8_env())
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual((dest / "question-bank/questions.js").read_text(encoding="utf-8"), before)

        refused = subprocess.run(
            [sys.executable, str(ROOT / "preview.py"), "--build-only", "--output", str(ROOT / "question-bank")],
            cwd=ROOT, capture_output=True, encoding="utf-8", env=utf8_env(),
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertTrue((ROOT / "question-bank/questions.json").is_file())


if __name__ == "__main__":
    unittest.main()
