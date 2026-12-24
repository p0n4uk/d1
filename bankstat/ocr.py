"""Локальный OCR: обмениваемся с Tesseract данными PNG и TSV без временных файлов."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import time
from threading import Lock

# Ограничиваем размер изображения в пикселях даже для нестандартно больших страниц.
MAX_SIDE = 3200
MAX_WORDS = 12000
# Вызовы PDFium для OCR, разметки и просмотра оригинала не должны выполняться одновременно.
RENDER_LOCK = Lock()


class OcrError(Exception):
    """Сообщение для пользователя без stderr, локальных путей и текста документа."""


def executable() -> str | None:
    if os.name == "nt":
        # Проверяем только абсолютные пути, чтобы не запустить чужой exe из рабочего каталога.
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(key)
            if root:
                candidate = Path(root) / "Tesseract-OCR" / "tesseract.exe"
                if candidate.is_file():
                    return str(candidate)
        paths = os.environ.get("PATH", "").split(os.pathsep)
        for folder in paths:
            candidate = Path(folder) / "tesseract.exe"
            if candidate.is_absolute() and candidate.is_file():
                return str(candidate)
        return None
    return shutil.which("tesseract")


def _tsv_words(data: bytes, image_size: tuple[int, int], page_size: tuple[float, float]) -> list[dict]:
    """Переводит координаты слов из пикселей в точки PDF для разметки и подсветки оригинала."""
    width, height = image_size
    sx, sy = page_size[0] / width, page_size[1] / height
    words = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        cells = line.split("\t", 11)
        if len(cells) != 12 or cells[0] != "5" or not cells[-1].strip():
            continue
        try:
            x, y, w, h = map(int, cells[6:10])
            confidence = float(cells[10])
        except ValueError:
            continue
        if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
            continue
        if len(words) >= MAX_WORDS:
            raise OcrError("На странице слишком много фрагментов. Разделите скан на части.")
        words.append({"text": cells[-1].strip(), "x0": x * sx, "x1": (x + w) * sx,
                      "top": y * sy, "bottom": (y + h) * sy, "confidence": confidence})
    return words


def _lines(words: list[dict]) -> list[list[dict]]:
    """Объединяет слова на одной высоте в строку, даже если OCR разделил столбцы на блоки."""
    lines = []
    anchor = None
    for word in sorted(words, key=lambda w: (w["top"] + w["bottom"], w["x0"])):
        mid = (word["top"] + word["bottom"]) / 2
        height = word["bottom"] - word["top"]
        if anchor is None or mid - anchor > max(1.5, 0.56 * min(height, anchor_height)):
            lines.append([])
            anchor, anchor_height = mid, height
        lines[-1].append(word)
    for line in lines:
        line.sort(key=lambda word: word["x0"])
    return lines


class OcrPage:
    """Адаптер для чтения сканов теми же правилами разметки, что и PDF с текстовым слоем."""

    def __init__(self, width: float, height: float, words: list[dict]):
        self.width, self.height = width, height
        self.chars = words
        self.lines = _lines(words)

    def crop(self, bbox):
        x0, top, x1, bottom = bbox
        return OcrPage(self.width, self.height, [
            word for word in self.chars
            if x0 <= (word["x0"] + word["x1"]) / 2 <= x1
            and top <= (word["top"] + word["bottom"]) / 2 <= bottom
        ])

    def extract_words(self):
        return self.chars

    def extract_text_lines(self):
        return [{"text": " ".join(w["text"] for w in line),
                 "x0": min(w["x0"] for w in line), "x1": max(w["x1"] for w in line),
                 "top": min(w["top"] for w in line), "bottom": max(w["bottom"] for w in line)}
                for line in self.lines]

    def extract_text(self):
        return "\n".join(line["text"] for line in self.extract_text_lines())


def recognize(page, deadline: float) -> OcrPage:
    binary = executable()
    if not binary:
        raise OcrError("Для сканов установите локальный Tesseract OCR с языками rus и eng.")
    width, height = float(page.width), float(page.height)
    if not (0 < width <= 5000 and 0 < height <= 5000):
        raise OcrError("Недопустимый размер сканированной страницы PDF.")
    resolution = min(250, MAX_SIDE * 72 / max(width, height))
    try:
        with RENDER_LOCK:
            image = page.to_image(resolution=resolution, force_mediabox=True).original
        size = image.size
        png = BytesIO()
        image.save(png, format="PNG")
    except Exception as exc:
        raise OcrError("Не удалось подготовить изображение страницы для OCR.") from exc
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    try:
        result = subprocess.run(
            [binary, "stdin", "stdout", "-l", "rus+eng", "--psm", "6",
             "--dpi", str(max(70, round(resolution))), "tsv"],
            input=png.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=remaining, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError from exc
    except OSError as exc:
        raise OcrError("Не удалось запустить локальный Tesseract OCR.") from exc
    if result.returncode:
        raise OcrError("Ошибка Tesseract OCR. Проверьте установку языков rus и eng.")
    words = _tsv_words(result.stdout, size, (width, height))
    if not words:
        raise OcrError("На скане не удалось прочитать текст. Проверьте качество и ориентацию страницы.")
    return OcrPage(width, height, words)

_session = ContextVar("bankstat_ocr_session", default=None)


@contextmanager
def ocr_session():
    """Повторно использует OCR первых двух страниц при подборе шаблона и импорте.

    Кеш существует только в пределах одного вызова сервиса: текст выписки
    не должен оставаться доступным следующему запросу.
    """
    cache = {}
    token = _session.set(cache)
    try:
        yield
    finally:
        cache.clear()
        _session.reset(token)


def read_page(page, deadline: float, data: bytes, page_number: int) -> OcrPage:
    cache = _session.get()
    if cache is None or page_number > 2:
        return recognize(page, deadline)
    key = sha256(data).digest(), page_number
    if key not in cache:
        cache[key] = recognize(page, deadline)
    return cache[key]
