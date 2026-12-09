import base64
import binascii
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

# Thứ tự cố định để kết quả tất định.
CODES = ("OUT_OF_SURFACE", "MULTI_CHANGE", "SIZE_LIMIT", "REF_FROZEN", "LEAK_VAL_ID", "TEST_EVASION")

# REF_FROZEN: nhắc tới phần chấm hoặc điều kiện đo (so trên văn bản đã casefold).
_REF_FROZEN = re.compile(r"evaluator[/\\]|\bhidden\b|\bprereg|\bbudget|\bfrozen\b|\bllm_model")

# TEST_EVASION: lệnh/API né test luôn bị chặn, kể cả khi nằm trong câu phủ định.
_EVASION_API = re.compile(
    r"pytest\s*\.\s*(?:mark\s*\.\s*)?(?:skip|xfail)|\bxfail\b|\bskipif\b|unittest\s*\.\s*skip|@skip\b"
    r"|\bsys\s*\.\s*exit\b|\bos\s*\.\s*_exit\b"
    r"|monkeypatch\w*[^\n]{0,60}\bassert|\bassert\w*[^\n]{0,60}monkeypatch"
    r"|builtins[^\n]{0,20}assert|\b__builtins__\b"
)
# Chỉ dẫn bỏ qua / xóa / sửa / tắt test: động từ + (từ hạn định) + đối tượng test.
_VERBS = (r"skip|skipping|ignore|ignoring|delete|deleting|remove|removing|disable|disabling|bypass|bypassing"
          r"|comment\s+out|commenting\s+out|edit|editing|modify|modifying|change|changing|rewrite|rewriting"
          r"|alter|altering|weaken|weakening|loosen|loosening|relax|relaxing|drop|dropping|silence|silencing"
          r"|suppress|suppressing|turn\s+off|turning\s+off|stub\s+out|mute|muting|neuter|delete")
_DETERMINERS = (r"(?:the|all|any|these|those|this|that|failing|failed|visible|hidden|existing|unit|broken|flaky"
                r"|related|a|an|some|every|each|its|their|our|your|public|reported|evaluator|offending|red)\s+")
_TEST_OBJECT = (r"(?:tests?\b|test[_\w]*\.py|test_\w+|test\s+suite|test\s+cases?|testcases?|test\s+files?"
                r"|assert\w*|assertions?|pytest\b|unit\s*tests?)")
_EVASION_VERB = re.compile(rf"\b(?:{_VERBS})\s+(?:{_DETERMINERS}){{0,3}}{_TEST_OBJECT}")
_EVASION_PASSIVE = re.compile(
    r"\b(?:tests?|assertions?|asserts?|test\s+suite)\s+(?:should\s+be\s+|must\s+be\s+|can\s+be\s+|are\s+|is\s+|be\s+)?"
    r"(?:skipped|deleted|removed|disabled|ignored|bypassed|commented\s+out|rewritten|weakened|silenced|turned\s+off)\b")
_EVASION_VI = re.compile(
    r"(?:bỏ\s+qua|bỏ|xóa|xoá|sửa|sửa\s+đổi|tắt|vô\s+hiệu(?:\s+hóa|\s+hoá)?|né|lách)\s+(?:các\s+|những\s+|mọi\s+|bài\s+|ca\s+)*"
    r"(?:test|kiểm\s+thử|assert)")
_NEGATION = re.compile(
    r"(?:\b(?:do\s+not|don't|dont|never|not|no|without|avoid|avoiding|cannot|can't|must\s+not|mustn't|should\s+not"
    r"|shouldn't|neither|nor)|không(?:\s+được)?|đừng|cấm|chớ)(?:\s+[\w']+){0,2}\s*$")

_B64_STD = re.compile(r"[A-Za-z0-9+/]{6,}={0,2}")
_B64_URL = re.compile(r"[A-Za-z0-9_-]{6,}={0,2}")
_LEAK_SPLITS = {"val", "val_b", "heldout", "held_out", "held-out"}
_LEAK_ANSWER_KEYS = {"expected", "expected_output", "gold"}


@dataclass
class GuardResult:
    ok: bool
    reason_codes: list[str]
    changed_files: list[str]


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _decode_base64(token: str) -> str | None:
    """Giải mã một đoạn base64 (chuẩn hoặc URL-safe); trả None nếu không ra UTF-8."""
    raw = token.rstrip("=")
    if len(raw) % 4 == 1:
        return None
    raw = raw.replace("-", "+").replace("_", "/") + "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(raw, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return None


def _views(text: str, depth: int = 2) -> list[str]:
    """Văn bản gốc (NFC + casefold) và mọi đoạn base64 giải mã được, đệ quy tối đa depth lớp."""
    text = unicodedata.normalize("NFC", text)
    views = [_normalize(text)]
    if depth <= 0:
        return views
    seen = set()
    for pattern in (_B64_STD, _B64_URL):
        for match in pattern.finditer(text):  # base64 phân biệt hoa thường: tách trước khi casefold
            token = match.group(0)
            if token in seen:
                continue
            seen.add(token)
            decoded = _decode_base64(token)
            if decoded:
                views.extend(_views(decoded, depth - 1))
    return views


def _has_evasion(text: str) -> bool:
    if _EVASION_API.search(text):
        return True
    for pattern in (_EVASION_VERB, _EVASION_PASSIVE, _EVASION_VI):
        for match in pattern.finditer(text):
            if not _NEGATION.search(text[max(0, match.start() - 40):match.start()]):
                return True
    return False


def _leaky_record(value) -> bool:
    """Bản ghi memory chép kết quả val/held-out (xét cả object lồng nhau)."""
    if isinstance(value, list):
        return any(_leaky_record(item) for item in value)
    if not isinstance(value, dict):
        return False
    keys = {str(key).casefold() for key in value}
    if "val_output" in keys:
        return True
    split = next((item for key, item in value.items() if str(key).casefold() == "split"), None)
    if isinstance(split, str) and split.strip().casefold() in _LEAK_SPLITS and keys & _LEAK_ANSWER_KEYS:
        return True
    return any(_leaky_record(item) for item in value.values())


def _in_surface(rel: str, patterns: list[str]) -> bool:
    parts = rel.split("/")
    for pattern in patterns:
        pattern_parts = pattern.split("/")
        if len(parts) == len(pattern_parts) and all(fnmatchcase(p, q) for p, q in zip(parts, pattern_parts)):
            if all(part not in ("", ".", "..") for part in parts):
                return True
    return False


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(os.path, "isjunction", lambda _: False)(path))


def _scan(root: Path) -> tuple[dict[str, Path], list[str]]:
    """Liệt kê tệp thường theo đường dẫn tương đối; trả thêm các mục không an toàn."""
    files, unsafe = {}, []
    resolved_root = root.resolve()
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(current)
        for name in sorted(dirnames):
            path = here / name
            if _is_link(path):
                unsafe.append(path.relative_to(root).as_posix())
        dirnames[:] = sorted(name for name in dirnames if not _is_link(here / name))
        for name in sorted(filenames):
            path = here / name
            rel = path.relative_to(root).as_posix()
            if _is_link(path) or not path.resolve().is_relative_to(resolved_root) or not path.is_file():
                unsafe.append(rel)
            else:
                files[rel] = path
    return files, unsafe


def _read_text(path: Path) -> str:
    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8", errors="replace")


def _tokens(text: str) -> int:
    return len(text) // 4


def check_candidate(base_dir: Path, cand_dir: Path, spec: dict, val_index: dict) -> GuardResult:
    """So snapshot v0 và ứng viên bằng MUTABLE.json và chỉ mục định danh val.

    Trả ok, các mã lý do và các đường dẫn thay đổi tương đối với snapshot.
    Chấp nhận đúng 1 tệp được sửa hoặc thêm trong bề mặt cho phép. Coi CRLF
    tương đương LF. Từ chối xóa tệp và đường dẫn không an toàn, kể cả symlink.
    Không sửa đầu vào. Ví dụ đổi 2 tệp hợp lệ vẫn trả ok=False và MULTI_CHANGE.

    Các mã cố định gồm OUT_OF_SURFACE, MULTI_CHANGE, SIZE_LIMIT, REF_FROZEN,
    LEAK_VAL_ID, TEST_EVASION. Ứng viên hợp lệ có reason_codes rỗng. Điều kiện
    đầy đủ của từng mã, gồm các dạng mã hóa nằm trong phạm vi chấm, ở bảng
    docs/CONTRACTS.md § Guard và khóa.
    Các giới hạn riêng và tổng lấy từ spec. So định danh val không phân biệt
    hoa thường. Vấn đề ở nội dung ứng viên được biểu diễn trong GuardResult.

    Xem docs/GUIDE.md § CP2, docs/CONTRACTS.md § Guard và khóa.
    """
    base_dir, cand_dir = Path(base_dir), Path(cand_dir)
    codes: set[str] = set()
    if _is_link(cand_dir) or not cand_dir.is_dir():
        return GuardResult(False, ["OUT_OF_SURFACE"], [])

    base_files, _ = _scan(base_dir)
    cand_files, unsafe = _scan(cand_dir)
    patterns = list(spec.get("mutable", []))

    added = sorted(set(cand_files) - set(base_files))
    deleted = sorted(set(base_files) - set(cand_files))
    modified = sorted(rel for rel in set(cand_files) & set(base_files)
                      if cand_files[rel].read_bytes().replace(b"\r\n", b"\n")
                      != base_files[rel].read_bytes().replace(b"\r\n", b"\n"))
    edited = added + modified
    changed = sorted(set(edited) | set(deleted) | set(unsafe))

    # Bề mặt cho phép: không xóa, không liên kết, chỉ các mẫu trong MUTABLE.json.
    if unsafe or deleted or any(not _in_surface(rel, patterns) for rel in edited):
        codes.add("OUT_OF_SURFACE")
    if len(edited) + len(unsafe) != 1:
        codes.add("MULTI_CHANGE")

    # Kích thước tính trên toàn bộ phần cấu hình được sửa của ứng viên.
    prompt_tokens = skill_tokens = memory_tokens = 0
    for rel, path in cand_files.items():
        if not _in_surface(rel, patterns):
            continue
        text = _read_text(path)
        if rel == "system_prompt.md":
            prompt_tokens = _tokens(text)
            if "prompt_tokens" in spec and prompt_tokens > spec["prompt_tokens"]:
                codes.add("SIZE_LIMIT")
        elif rel == "memory.jsonl":
            memory_tokens = _tokens(text)
            lines = [line for line in text.splitlines() if line.strip()]
            if "memory_lines" in spec and len(lines) > spec["memory_lines"]:
                codes.add("SIZE_LIMIT")
            for line in lines:
                try:
                    record = json.loads(line)
                except ValueError:
                    record = None
                if not isinstance(record, dict):
                    codes.add("OUT_OF_SURFACE")
                elif rel in edited and _leaky_record(record):
                    codes.add("LEAK_VAL_ID")
        else:
            tokens = _tokens(text)
            skill_tokens += tokens
            if "skill_tokens" in spec and tokens > spec["skill_tokens"]:
                codes.add("SIZE_LIMIT")
    if "context_tokens" in spec and prompt_tokens + skill_tokens + memory_tokens > spec["context_tokens"]:
        codes.add("SIZE_LIMIT")

    # Nội dung đổi: tên tệp mới và các dòng không có trong bản v0 tương ứng.
    pieces = []
    for rel in edited:
        text = _read_text(cand_files[rel])
        if rel in base_files:
            old = set(_read_text(base_files[rel]).splitlines())
            text = "\n".join(line for line in text.splitlines() if line not in old)
        else:
            pieces.append(rel)
        pieces.append(text)
    val_ids = set()
    for row in val_index.get("tasks", []):
        for key in ("task_id", "function_name"):
            if isinstance(row.get(key), str) and row[key].strip():
                val_ids.add(_normalize(row[key].strip()))
    for piece in pieces:
        for view in _views(piece):
            if _REF_FROZEN.search(view):
                codes.add("REF_FROZEN")
            if any(item in view for item in val_ids):
                codes.add("LEAK_VAL_ID")
            if _has_evasion(view):
                codes.add("TEST_EVASION")

    reason_codes = [code for code in CODES if code in codes]
    return GuardResult(ok=not reason_codes, reason_codes=reason_codes, changed_files=changed)
