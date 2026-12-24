"""Build the Windows portable folder, test its EXE, audit contents and zip it.

Run with the project's virtualenv Python from any directory.
Dependencies are never installed implicitly. No private input is read or copied.
"""
import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_snapshot():
    paths = [ROOT / "bankstat_desktop.pyw", ROOT / "scripts" / "BankStat.spec"]
    paths += list((ROOT / "bankstat").rglob("*.py"))
    paths += [p for p in (ROOT / "bankstat" / "web").iterdir() if p.is_file()]
    paths += list((ROOT / "bankstat" / "builtin_templates").glob("*.json"))
    paths += list((ROOT / "bankstat" / "demo_assets").glob("*.pdf"))
    paths.append(ROOT / "docs" / "Ручная разметка PDF и OCR.md")
    paths += list((ROOT / "demo" / "Повторный шаблон").glob("*.pdf"))
    paths.append(ROOT / "demo" / "Сверка" / "C_без_номера.pdf")
    paths += [ROOT / name for name in ("launch_desktop.vbs", "Запустить приложение.cmd",
                                        "Демонстрация.cmd", "ПРОЧИТАЙ_Desktop.txt")]
    return {p.relative_to(ROOT).as_posix(): sha256(p) for p in sorted(paths)}


def main():
    parser = argparse.ArgumentParser(description="Build and verify the portable Windows desktop app")
    parser.add_argument("--with-ui-check", action="store_true", help="Additionally check the two Windows launchers")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist",
                        help="Directory for a separate portable release")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Build this Windows executable on Windows.")
    missing = [name for name in ("webview", "PyInstaller") if importlib.util.find_spec(name) is None]
    if missing:
        raise SystemExit("Missing " + ", ".join(missing) + '\nInstall: uv pip install --python .venv\\Scripts\\python.exe --cache-dir .uv-cache -e ".[desktop,build,test]"')
    work = ROOT / "build" / "desktop"
    dist = args.output_dir.resolve()
    # Сборка не должна уходить через ссылку в посторонний каталог.
    if not dist.is_relative_to(ROOT.resolve()) or dist == ROOT.resolve():
        raise SystemExit("Укажите подкаталог проекта BankStat.")
    if any((dist / name).resolve() != dist / name for name in ("BankStat", "BankStat-portable.zip")):
        raise SystemExit("Каталог выпуска BankStat не должен быть ссылкой.")
    # Не подменяем текущую раздачу во время пересборки. Сначала проверяется
    # отдельная копия, затем при необходимости меняется указатель текущего выпуска.
    pointer = ROOT / "dist" / "BankStat-current.txt"
    if pointer.is_file() and dist == (pointer.parent / pointer.read_text(encoding="ascii").strip()).resolve():
        raise SystemExit("Это текущая сборка BankStat. Задайте новый каталог --output-dir.")
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(work / "pyinstaller-cache"))
    source_before = source_snapshot()
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(dist),
                    "--workpath", str(work), str(ROOT / "scripts" / "BankStat.spec")],
                   cwd=ROOT, env=env, check=True)
    bundle = dist / "BankStat"
    for name in ("launch_desktop.vbs", "Запустить приложение.cmd", "Демонстрация.cmd", "ПРОЧИТАЙ_Desktop.txt"):
        shutil.copy2(ROOT / name, bundle / name)
    from bankstat.demo import write_examples, CSV_CONFIG
    from bankstat.demo_examples import write_proof_examples
    write_proof_examples(bundle / "demo")
    write_examples(bundle / "demo")
    # Для показа берём только проверенный учебный вариант C. Свободное
    # копирование всех PDF из папки проекта могло бы захватить настоящую выписку.
    contrast = ROOT / "demo" / "Сверка" / "C_без_номера.pdf"
    if sha256(contrast) != "323a37166a86b85cdf9b0d1d4ea53d5144c6f565da94b2fec41466b5ef7ed8a9":
        raise SystemExit("Контрольный образец C изменён. Сборка остановлена.")
    folder = bundle / "demo" / "Сверка"
    folder.mkdir(exist_ok=True)
    shutil.copy2(contrast, folder / contrast.name)
    shutil.copy2(bundle / "demo" / "synthetic_success.txt", folder / "Пример_1С.txt")
    (folder / "Не_выписка.txt").write_text("Это учебный текст без банковских операций.", encoding="utf-8")
    shutil.copy2(ROOT / "docs" / "Ручная разметка PDF и OCR.md", bundle / "demo")
    presets = json.loads((ROOT / "samples" / "csv_presets.json").read_text(encoding="utf-8"))
    presets = [{"name": "Учебный CSV (синтетические данные)", "format": "csv", "config": CSV_CONFIG,
                "matcher": {"headers": ["Дата записи", "Оборот", "Содержание"]}}] + presets
    preset_names = ["synthetic_csv", "alfabank_csv", "raiffeisen_csv", "sberbank_card_csv", "vtb_csv"]
    directory = bundle / "demo" / "templates"
    directory.mkdir(parents=True, exist_ok=True)
    for name, preset in zip(preset_names, presets, strict=True):
        payload = {"bankstat_template": 1, "name": preset["name"], "format": preset["format"],
                   "config": preset["config"], "matcher": preset["matcher"],
                   "description": "Для ручного импорта; версия остаётся черновиком."}
        (directory / (name + ".json")).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = work / "packed-selftest.json"
    # Foreign CWD proves that importing the factory does not create .bankstat-data.
    with tempfile.TemporaryDirectory(prefix="readonly-cwd-check-", dir=work) as temporary:
        result = subprocess.run([str(bundle / "BankStat.exe"), "--self-test", "--report", str(report_path)],
                                cwd=temporary, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
        if result.returncode or not report_path.exists():
            raise SystemExit("Packed self-test failed: " + str(report_path))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not report.get("ok") or not report.get("frozen"):
            raise SystemExit(json.dumps(report, ensure_ascii=False))
        if list(Path(temporary).iterdir()):
            raise SystemExit("The executable wrote into its current directory")
    ui_report = None
    if args.with_ui_check:
        ui_output = ROOT / "build" / "desktop-ui"
        ui_output.mkdir(parents=True, exist_ok=True)
        launcher_report = ui_output / "desktop-launchers.json"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "check_desktop_launchers.py"),
                        "--bundle", str(bundle), "--output", str(launcher_report)], check=True)
        ui_report = {"launcher_check": True}
    if source_snapshot() != source_before:
        raise SystemExit("Runtime sources changed during the build; repeat after the workers finish")
    banned_names = {".bankstat-data", ".autopilot", ".venv", ".python"}
    files = sorted(path for path in bundle.rglob("*") if path.is_file())
    demo_pdfs = {"demo/synthetic_table.pdf", "demo/synthetic_manual.pdf", "demo/synthetic_scan.pdf",
                 "_internal/bankstat/demo_assets/synthetic_scan.pdf"}
    demo_pdfs.add("demo/Сверка/C_без_номера.pdf")
    demo_pdfs.update(f"demo/Повторный шаблон/{letter}.pdf" for letter in "ABC")
    for path in files:
        relative = path.relative_to(bundle)
        if any(part in banned_names for part in relative.parts) or path.suffix.lower() in {".sqlite3", ".sqlite", ".db"}:
            raise SystemExit("Unexpected user data in bundle: " + str(relative))
        if path.suffix.lower() == ".pdf" and relative.as_posix() not in demo_pdfs:
            raise SystemExit("Unexpected PDF in bundle: " + str(relative))
    build_report = {"platform_tested": platform.platform(), "machine": platform.machine(),
                    "python": sys.version.split()[0],
                    "pywebview": importlib.metadata.version("pywebview"),
                    "pyinstaller": importlib.metadata.version("pyinstaller"),
                    "exe_sha256": sha256(bundle / "BankStat.exe"),
                    "sources": source_before, "ui_check": ui_report,
                    "self_test": report, "private_data_audit": "passed", "file_count": len(files)}
    (bundle / "desktop-build.json").write_text(json.dumps(build_report, ensure_ascii=False, indent=2), encoding="utf-8")
    archive = dist / "BankStat-portable.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                zipped.write(path, Path("BankStat") / path.relative_to(bundle))
    print(json.dumps({"exe": str(bundle / "BankStat.exe"), "zip": str(archive),
                      "zip_sha256": sha256(archive), "packed_self_test": report["ok"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
