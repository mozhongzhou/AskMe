"""Coach material loading: local PDF text layers and text files.

Used by the Panel upload endpoint (bytes) and by TaskService / ContextAssembler
for local file paths (e.g. ``/path/to/paper.pdf``).
"""
from __future__ import annotations

import io
import os
import re
import threading
from urllib.parse import unquote, urlparse

from ..errors import ValidationError, i18n_details

MAX_COACH_MATERIAL_CHARS = 60000
MAX_MATERIAL_FILE_BYTES = 15 * 1024 * 1024
TEXT_SUFFIXES = (".txt", ".md", ".markdown", ".text")
SUPPORTED_SUFFIXES = (".pdf",) + TEXT_SUFFIXES


def normalize_local_path(raw: str) -> str:
    """Normalize a user-supplied local path (quotes, JSON-escaped slashes, file:// URLs)."""
    value = str(raw or "").strip()
    if not value:
        return ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    # Windows "copy as JSON" / double-escaped drive paths: C:\\dir\\... -> C:\dir\...
    if re.match(r"^[A-Za-z]:\\\\", value):
        value = value.replace("\\\\", "\\")
    if value.lower().startswith("file:"):
        parsed = urlparse(value)
        path = unquote(parsed.path or "")
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:].replace("/", "\\")
        elif re.match(r"^/[A-Za-z]:\\", path):
            path = path[1:]
        value = path
    return value.strip()


def looks_like_local_path(raw: str) -> bool:
    value = normalize_local_path(raw)
    if not value:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return True
    if value.startswith("\\\\") or value.startswith("//"):
        return True
    if value.startswith("/"):
        return True
    return False


def _clean_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _truncate(text: str) -> tuple[str, bool]:
    text = _clean_text(text)
    if len(text) > MAX_COACH_MATERIAL_CHARS:
        return text[:MAX_COACH_MATERIAL_CHARS], True
    return text, False


def extract_text_from_bytes(data: bytes, file_name: str) -> tuple[str, bool]:
    """Extract plain text from PDF (text layer) or text/markdown bytes.

    Returns ``(text, truncated)``; raises ValidationError with a user-readable
    message on unsupported/empty/scanned/encrypted files.
    """
    if not data:
        raise ValidationError("材料文件为空", details=i18n_details("material.empty"))
    suffix = os.path.splitext(str(file_name or "").strip())[1].lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except Exception as exc:  # pragma: no cover - dependency is declared
            raise ValidationError("当前环境缺少 PDF 解析组件（pypdf），请改用文本粘贴", details=i18n_details("material.pdfUnsupported")) from exc
        try:
            reader = PdfReader(io.BytesIO(data))
            if getattr(reader, "is_encrypted", False):
                try:
                    reader.decrypt("")
                except Exception as exc:
                    raise ValidationError("PDF 已加密，无法读取；请先解除密码或导出文本", details=i18n_details("material.pdfEncrypted")) from exc
            parts: list[str] = []
            for page in reader.pages:
                try:
                    parts.append(page.extract_text() or "")
                except Exception:
                    continue
            text = _clean_text("\n".join(parts))
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError("PDF 读取失败：文件可能损坏或格式不受支持", details=i18n_details("material.pdfCorrupt")) from exc
        if not text:
            raise ValidationError("未能从 PDF 提取文字（可能是扫描版/图片型 PDF）；请先 OCR 或粘贴正文", details=i18n_details("material.pdfNoText"))
        return _truncate(text)
    if not suffix or suffix in TEXT_SUFFIXES:
        text = _clean_text(data.decode("utf-8-sig", errors="replace"))
        if not text:
            raise ValidationError("材料文件没有文字内容", details=i18n_details("material.noText"))
        return _truncate(text)
    raise ValidationError(f"不支持的材料文件类型：{suffix}（仅支持 .pdf / .txt / .md）", details=i18n_details("material.unsupportedType", suffix=suffix))


def extract_text_from_path(raw_path: str) -> tuple[str, bool, str]:
    """Read a local file and extract text. Returns ``(text, truncated, normalized_path)``."""
    path = normalize_local_path(raw_path)
    if not path or not looks_like_local_path(path):
        raise ValidationError("本地材料路径必须是绝对路径（例如 C:\\...\\paper.pdf）", details=i18n_details("material.pathNotAbsolute"))
    if not os.path.exists(path):
        raise ValidationError("本地材料文件不存在：" + path, details=i18n_details("material.pathNotFound", path=path))
    if not os.path.isfile(path):
        raise ValidationError("本地材料路径不是文件：" + path, details=i18n_details("material.pathNotFile", path=path))
    if os.path.getsize(path) > MAX_MATERIAL_FILE_BYTES:
        raise ValidationError("材料文件过大（上限 15MB）", details=i18n_details("material.tooLarge", limitMb=15))
    with open(path, "rb") as fh:
        data = fh.read()
    text, truncated = extract_text_from_bytes(data, path)
    return text, truncated, path


_PATH_CACHE: dict[tuple[str, int, int], tuple[str, bool]] = {}
_PATH_CACHE_LOCK = threading.Lock()
_PATH_CACHE_MAX = 8


def load_text_from_path_cached(raw_path: str) -> tuple[str, bool]:
    """Cached extract for read paths (ContextAssembler / recommendation fallback)."""
    path = normalize_local_path(raw_path)
    st = os.stat(path)
    key = (path, int(st.st_mtime_ns), int(st.st_size))
    with _PATH_CACHE_LOCK:
        hit = _PATH_CACHE.get(key)
        if hit is not None:
            return hit
    text, truncated, _norm = extract_text_from_path(path)
    with _PATH_CACHE_LOCK:
        _PATH_CACHE[key] = (text, truncated)
        if len(_PATH_CACHE) > _PATH_CACHE_MAX:
            for old in list(_PATH_CACHE)[: len(_PATH_CACHE) - _PATH_CACHE_MAX]:
                _PATH_CACHE.pop(old, None)
    return text, truncated
