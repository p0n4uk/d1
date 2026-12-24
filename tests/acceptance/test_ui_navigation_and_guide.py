"""UI navigation controls, disabled cursor fix and built-in documentation tab."""

from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient

from bankstat.api import create_app


ROOT = Path(__file__).resolve().parents[2]


def test_ui_exposes_documentation_tab_and_navigation_controls(tmp_path):
    with TestClient(create_app(tmp_path / "store.sqlite3", tmp_path / "sources")) as client:
        page = client.get("/")
        assert page.status_code == 200
        html = page.text
        for required_id in (
            'id="tab-btn-workspace"',
            'id="tab-btn-guide"',
            'id="tab-workspace"',
            'id="tab-guide"',
            'id="guide-back-workspace"',
            'id="guide-search"',
            'id="guide-quickstart"',
            'id="guide-formats"',
            'id="guide-templates"',
            'id="guide-pdf"',
            'id="guide-review"',
            'id="guide-rules"',
            'id="guide-export-1c"',
            'id="guide-storage"',
            'id="pdf-prev-page"',
            'id="pdf-next-page"',
            'id="correction-author"',
        ):
            assert required_id in html, required_id
        assert 'href="/docs" target="_blank"' in html

        css = client.get("/web/style.css").text
        assert "button:disabled{opacity:.45;cursor:not-allowed" in css
        assert "button.is-busy{cursor:wait" in css
        assert "button:disabled{opacity:.5;cursor:wait}" not in css

        script = client.get("/web/app.js").text
        for fragment in (
            "function switchTab(",
            "function setSourcePdfPage(",
            "function syncPdfNavButtons(",
            "function syncAcceptState(",
            "data-history-limit",
            "data-page-limit",
            'id="source-prev"',
            'id="source-next"',
            'id="source-pdf-prev"',
            'id="source-pdf-next"',
        ):
            assert fragment in script, fragment


def test_web_scripts_have_valid_javascript_syntax():
    node = shutil.which("node")
    if not node:
        return
    for filename in ("app.js", "desktop.js"):
        path = ROOT / "bankstat" / "web" / filename
        result = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, f"{filename}: {result.stderr}"
