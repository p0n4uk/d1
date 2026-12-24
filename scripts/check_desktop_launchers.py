"""Exercise the two double-click entry points with isolated LocalAppData."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist" / "BankStat")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "desktop-launchers.json")
    parser.add_argument("--project-launchers", action="store_true", help="Exercise launcher files from the project root")
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    launch_dir = ROOT if args.project_launchers else bundle
    if args.project_launchers:
        pointer = (ROOT / "dist" / "BankStat-current.txt").read_text(encoding="ascii").strip()
        assert (ROOT / "dist" / pointer / "BankStat").resolve() == bundle, "Project launcher points at a different release"
    report = []
    for launcher, demo in ((launch_dir / "Запустить приложение.cmd", False),
                           (launch_dir / "Демонстрация.cmd", True)):
        with tempfile.TemporaryDirectory(prefix="bankstat-launcher-", ignore_cleanup_errors=True) as temporary:
            env = dict(os.environ, LOCALAPPDATA=temporary)
            command = [str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"), "/d", "/c", str(launcher)]
            metadata = Path(temporary) / "BankStat" / "desktop-instance.json"
            client = build_opener(ProxyHandler({}))
            def launch():
                subprocess.run(command, env=env, cwd=temporary, check=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
            launch()
            deadline = time.monotonic() + 25
            while not metadata.exists():
                if time.monotonic() > deadline:
                    raise RuntimeError("Launcher did not start: " + str(launcher))
                time.sleep(0.1)
            info = json.loads(metadata.read_text())
            headers = {"X-BankStat-Token": info["token"]}
            try:
                with client.open(Request(info["url"] + "/desktop/info", headers=headers), timeout=5) as response:
                    state = json.loads(response.read())
                assert state["demo"] is demo
                assert Path(state["data_dir"]) == Path(temporary) / "BankStat" / ("demo" if demo else "work")
                launch()
                time.sleep(1)
                assert json.loads(metadata.read_text())["pid"] == info["pid"], "Duplicate instance was started"
                from bankstat.desktop_smoke import multipart
                sample = bundle / "demo" / "synthetic_success.txt"
                body, upload_headers = multipart(sample.name, sample.read_bytes())
                with client.open(Request(info["url"] + "/api/documents", data=body,
                                         headers=headers | upload_headers), timeout=10) as response:
                    saved_job = json.loads(response.read())["job_id"]
            finally:
                client.open(Request(info["url"] + "/desktop/close", data=b"{}", headers=headers), timeout=5).close()
            deadline = time.monotonic() + 15
            while metadata.exists():
                if time.monotonic() > deadline:
                    raise RuntimeError("Launcher app did not close")
                time.sleep(0.1)
            with socket.socket() as probe:
                probe.settimeout(1)
                assert probe.connect_ex(("127.0.0.1", int(info["url"].rsplit(":", 1)[1]))) != 0
            launch()
            deadline = time.monotonic() + 25
            while not metadata.exists():
                if time.monotonic() > deadline:
                    raise RuntimeError("Launcher did not restart")
                time.sleep(0.1)
            restarted = json.loads(metadata.read_text())
            restarted_headers = {"X-BankStat-Token": restarted["token"]}
            try:
                with client.open(Request(restarted["url"] + "/api/jobs", headers=restarted_headers), timeout=5) as response:
                    history = json.loads(response.read())
                assert saved_job in {job["id"] for job in history["items"]}, "Job was lost after process restart"
            finally:
                client.open(Request(restarted["url"] + "/desktop/close", data=b"{}", headers=restarted_headers), timeout=5).close()
            deadline = time.monotonic() + 15
            while metadata.exists():
                if time.monotonic() > deadline:
                    raise RuntimeError("Restarted app did not close")
                time.sleep(0.1)
            report.append({"launcher": str(launcher), "demo": demo, "repeat_reused_pid": True,
                           "localappdata": True, "closed": True, "history_after_process_restart": True})
    result = {"ok": True, "bundle": str(bundle), "launchers": report}
    output = args.output.resolve()
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
