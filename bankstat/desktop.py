"""Настольное приложение с одним экземпляром и локальным сервером FastAPI в отдельном потоке."""
from __future__ import annotations

import argparse
import ctypes
import http.cookiejar
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from starlette.requests import Request as ApiRequest

ASSETS = Path(__file__).parent
COOKIE = "bankstat_desktop"
LOG = logging.getLogger(__name__)


def data_root() -> Path:
    """Выбирает каталог данных пользователя независимо от места установки и запуска EXE."""
    location = os.environ.get("LOCALAPPDATA", "")
    if location and Path(location).is_absolute():
        return Path(location) / "BankStat"
    if os.name == "nt":
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x1C, None, 0, buffer) == 0:
            return Path(buffer.value) / "BankStat"
        raise RuntimeError("Не найден LocalAppData")
    return Path.home() / ".local" / "share" / "BankStat"


class InstanceLock:
    """Блокировка привязана к открытому файлу. ОС снимет её даже при аварийном завершении."""
    def __init__(self, root: Path):
        self.root = root
        self.file = None
        self.metadata = root / "desktop-instance.json"

    def acquire(self) -> bool:
        self.root.mkdir(parents=True, exist_ok=True)
        handle = (self.root / "desktop.lock").open("a+b")
        handle.seek(0, os.SEEK_END)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.file = handle
        return True

    def publish(self, server: DesktopServer):
        # Второй запуск может прочитать адрес сразу после старта. Публикуем
        # готовый JSON одной заменой, не меняя сам файл блокировки.
        pending = self.metadata.with_suffix(".tmp")
        pending.write_text(json.dumps({"pid": os.getpid(), "url": server.url,
                                       "token": server.token, "demo": server.demo}), encoding="utf-8")
        pending.replace(self.metadata)

    def release(self):
        if self.file is None:
            return
        try:
            self.metadata.unlink(missing_ok=True)
        finally:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()
            self.file = None


def local_client():
    return build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))


def activate_existing(lock: InstanceLock, demo: bool) -> bool:
    try:
        info = json.loads(lock.metadata.read_text(encoding="utf-8"))
        port = int(info["url"].rsplit(":", 1)[1])
        if info["url"] != f"http://127.0.0.1:{port}" or not 1 <= port <= 65535:
            return False
        request = Request(info["url"] + "/desktop/activate", method="POST",
                          data=json.dumps({"demo": demo}).encode(),
                          headers={"X-BankStat-Token": info["token"], "Content-Type": "application/json"})
        with local_client().open(request, timeout=1) as response:
            return response.status == 200
    except HTTPError as exc:
        if exc.code == 409:
            raise RuntimeError("Уже открыт другой режим. Закройте его окно и повторите запуск.") from exc
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return False


class DesktopServer:
    def __init__(self, directory: Path, *, demo: bool = False):
        self.directory = directory.resolve()
        self.demo = demo
        self.token = secrets.token_urlsafe(32)
        self.activation = threading.Event()
        self.close_requested = threading.Event()
        self.socket = self.thread = self.server = self.error = None
        self.jobs = []

    def start(self):
        import uvicorn
        from .api import create_app
        from .demo import EXAMPLE_FILES, PDF_EXERCISES, prepare_demo
        from fastapi import HTTPException
        from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

        self.directory.mkdir(parents=True, exist_ok=True)
        if self.demo:
            self.jobs = prepare_demo(self.directory)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Передаём серверу этот же сокет: между выбором порта и запуском
        # другой процесс не успеет занять найденный порт.
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        app = create_app(self.directory / "bankstat.sqlite3", self.directory / "sources", demo=self.demo)
        index = (ASSETS / "web" / "index.html").read_text(encoding="utf-8").replace(
            "</head>", '<link rel="stylesheet" href="/web/desktop-docs.css">'
                       '<script src="/web/desktop.js" defer></script></head>').replace(
            'href="/docs" target="_blank" rel="noopener"', 'href="/docs" id="desktop-openapi-link" aria-haspopup="dialog"')

        if self.demo:
            index = index.replace('<!-- demo:proof -->', '<div id="template-proof"></div>').replace(
                '</head>', '<link rel="stylesheet" href="/web/template-proof.css">'
                           '<script src="/web/template-proof.js" defer></script></head>')

        def valid_token(value: str) -> bool:
            # Сравниваем байты: для строки с символами вне ASCII compare_digest вызовет исключение.
            return secrets.compare_digest(value.encode("utf-8"), self.token.encode("ascii"))

        @app.middleware("http")
        async def desktop_session(request, call_next):
            if request.headers.get("host") != f"127.0.0.1:{self.port}":
                return JSONResponse({"detail": "Invalid host"}, status_code=403)
            if request.headers.get("origin") not in (None, self.url):
                return JSONResponse({"detail": "Invalid origin"}, status_code=403)
            supplied = request.query_params.get("desktop_token", "")
            if request.method == "GET" and request.url.path == "/" and valid_token(supplied):
                # После первого входа WebView2 использует cookie. В адресах
                # страниц и переходах по справке токен больше не нужен.
                response = RedirectResponse("/", status_code=303)
                response.set_cookie(COOKIE, self.token, httponly=True, samesite="strict")
                response.headers["Referrer-Policy"] = "no-referrer"
                return response
            credential = request.cookies.get(COOKIE, "") or request.headers.get("X-BankStat-Token", "")
            if not valid_token(credential):
                return JSONResponse({"detail": "Desktop session required"}, status_code=403)
            if request.method == "GET" and request.url.path == "/":
                return HTMLResponse(index, headers={"Cache-Control": "no-store"})
            # Справка работает внутри текущего сеанса и не загружает ресурсы из CDN.
            if request.method == "GET" and request.url.path in ("/docs", "/redoc"):
                return FileResponse(ASSETS / "web" / "openapi.html", headers={
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": "default-src 'self'; img-src data:; frame-ancestors 'self'; "
                                               "object-src 'none'; base-uri 'none'; form-action 'none'",
                })
            return await call_next(request)

        @app.get("/desktop/info", include_in_schema=False)
        def desktop_info():
            return {"desktop": True, "demo": self.demo, "data_dir": str(self.directory),
                    "pid": os.getpid(), "jobs": self.jobs, "exercises": PDF_EXERCISES if self.demo else []}

        @app.post("/desktop/activate", include_in_schema=False)
        async def activate(request: ApiRequest):
            payload = await request.json()
            if not isinstance(payload, dict) or payload.get("demo") is not self.demo:
                raise HTTPException(409, "Another mode is open")
            self.activation.set()
            return {"activated": True}

        @app.get("/desktop/samples/{filename}", include_in_schema=False)
        def sample(filename: str):
            if not self.demo or filename not in EXAMPLE_FILES:
                raise HTTPException(404)
            return FileResponse(self.directory / "examples" / filename, filename=filename)

        @app.post("/desktop/close", include_in_schema=False)
        def close_window():
            self.close_requested.set()
            return {"closing": True}

        self.server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=self.port, loop="asyncio", http="h11", ws="none",
            lifespan="on", log_config=None, access_log=False, proxy_headers=False,
            timeout_keep_alive=1, timeout_graceful_shutdown=3))

        def serve():
            try:
                self.server.run(sockets=[self.socket])
            except BaseException as exc:
                self.error = exc

        self.thread = threading.Thread(target=serve, name="bankstat-api", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Локальный сервер не запустился") from self.error
            time.sleep(0.025)
        return self

    @property
    def entry_url(self):
        return self.url + "/?" + urlencode({"desktop_token": self.token})

    def stop(self):
        if self.server:
            self.server.should_exit = True
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=8)
        if self.socket:
            self.socket.close()
        if self.thread and self.thread.is_alive():
            raise RuntimeError("Локальный сервер не завершился за 8 секунд")

    def __enter__(self):
        try:
            return self.start()
        except BaseException:
            self.stop()
            raise

    def __exit__(self, *args):
        self.stop()


def configure_webview():
    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
    return webview


def run_window(server: DesktopServer, test_download_dir: Path | None = None):
    webview = configure_webview()
    original_download_handler = None
    if test_download_dir is not None:
        # Только для интеграционного теста: WebView2 выполняет настоящую загрузку,
        # но путь сохраняемого файла задаём вместо системного диалога.
        from webview.platforms.edgechromium import EdgeChrome
        test_download_dir = test_download_dir.resolve()
        test_download_dir.mkdir(parents=True, exist_ok=True)
        original_download_handler = EdgeChrome.on_download_starting
        def test_download_handler(engine, sender, args):
            if not webview.settings["ALLOW_DOWNLOADS"]:
                args.Cancel = True
                return
            args.ResultFilePath = str(test_download_dir / Path(str(args.ResultFilePath)).name)
            args.Handled = True
        EdgeChrome.on_download_starting = test_download_handler
    window = webview.create_window(
        "Банковские выписки" + (" — СИНТЕТИЧЕСКИЕ ДАННЫЕ" if server.demo else ""),
        server.entry_url, width=1280, height=900, min_size=(920, 640), text_select=True, hidden=test_download_dir is not None)
    closed = threading.Event()
    window.events.closed += lambda *args: closed.set()

    def activation_loop():
        while not closed.wait(0.2):
            if server.close_requested.is_set() or not server.thread.is_alive():
                window.destroy()
                return
            if server.activation.is_set():
                server.activation.clear()
                window.restore()
                window.show()
    try:
        webview.start(activation_loop, gui="edgechromium", debug=False, private_mode=True,
                      storage_path=str(server.directory / "webview"))
    finally:
        closed.set()
        if original_download_handler is not None:
            EdgeChrome.on_download_starting = original_download_handler
    if server.error:
        raise RuntimeError("Локальный сервер завершился с ошибкой") from server.error


def notify(message: str):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, message, "Банковские выписки", 0x10)
    elif sys.stderr:
        print(message, file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Банковские выписки — настольное приложение")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--self-test", "--smoke-test", dest="self_test", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--data-dir", type=Path, help="Корень данных для изолированной проверки")
    parser.add_argument("--ui-test-download-dir", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.self_test:
        from .desktop_smoke import self_test
        return self_test(args.report)
    lock = handler = None
    try:
        root = (args.data_dir or data_root()).resolve()
        lock = InstanceLock(root)
        deadline = time.monotonic() + 20
        while not lock.acquire():
            if activate_existing(lock, args.demo):
                return 0
            if time.monotonic() >= deadline:
                raise RuntimeError("Другой экземпляр запускается или завершает работу. Повторите через несколько секунд.")
            time.sleep(0.15)
        handler = RotatingFileHandler(root / "desktop.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        with DesktopServer(root / ("demo" if args.demo else "work"), demo=args.demo) as server:
            lock.publish(server)
            run_window(server, args.ui_test_download_dir)
        return 0
    except Exception as exc:
        LOG.exception("Desktop startup/runtime failure")
        notify(str(exc) + "\nДля окна нужны Microsoft Edge WebView2 Runtime и pywebview."
               "\nЖурнал: LocalAppData\\BankStat\\desktop.log")
        return 1
    finally:
        if lock:
            lock.release()
        if handler:
            LOG.removeHandler(handler)
            handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
