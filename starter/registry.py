import shutil
import tempfile
from pathlib import Path

# Giữ nguyên tên smoke ở mức module: test thay hàm này bằng bản giả.
# Cho sẵn thêm: harness.registry_ops.snapshot(registry_dir, version) kiểm schema
# state, checksum memory và manifest <version>.sha256.json; harness.contracts có
# file_hash, tree_hash, write_json, atomic_text; tools.lock có verify.
from harness.contracts import atomic_text, file_hash, read_json, tree_hash, write_json
from harness.registry_ops import ReleaseBlocked, smoke, smoke_label, snapshot
from tools import lock as candidate_lock

SMOKE_REQUIRED = 3


def _smoke_ok(result) -> bool:
    return isinstance(result, dict) and result.get("passed") == result.get("total") == SMOKE_REQUIRED


def _active(registry_dir: Path) -> str:
    path = Path(registry_dir) / "ACTIVE"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def release(version: str, gate_report: Path, lock: Path, approve: bool) -> dict:
    """Nhận phiên bản v1, đường dẫn biên bản gate, lock và phê duyệt tường minh.

    lock là <workspace>/results/lock.json, vì vậy workspace = lock.parent.parent
    và registry = workspace/"versions". Trình tự:

    1. Chặn khi approve khác True hoặc version khác "v1".
    2. tools.lock.verify(workspace, lock) xác minh ứng viên và PREREG còn khớp.
    3. Biên bản gate phải ACCEPT, exit_code 0, lock_hash bằng file_hash(lock),
       cand_hash và prereg_hash khớp lock.
    4. Chép candidates/<tên trong lock> sang thư mục tạm, ghi lại
       state.json.memory_sha256 = file_hash(memory.jsonl).
    5. smoke(thư mục tạm, workspace) trả {"passed": 3, "total": 3} mới đi tiếp.
    6. Tạo versions/v1 (đã có mà tree_hash khác thì chặn), ghi
       versions/v1.sha256.json = {"snapshot_hash": ...}, rồi atomic_text ACTIVE.

    Trả {"active": "v1", "smoke": "3/3", "snapshot_hash": ...}; smoke là chuỗi
    do smoke_label tạo. Mọi điều kiện không đạt ném ReleaseBlocked và giữ
    ACTIVE. Ví dụ smoke 2/3 chặn phát hành v1.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    if approve is not True:
        raise ReleaseBlocked("Release cần phê duyệt tường minh (--approve)")
    if version != "v1":
        raise ReleaseBlocked("Chỉ phát hành được v1")
    lock = Path(lock)
    workspace = lock.parent.parent
    registry = workspace / "versions"
    try:
        locked = candidate_lock.verify(workspace, lock)
        report = read_json(gate_report)
        if not isinstance(report, dict) or report.get("decision") != "ACCEPT" or report.get("exit_code") != 0:
            raise ReleaseBlocked("Gate chưa ACCEPT với mã thoát 0")
        if (report.get("lock_hash") != file_hash(lock) or report.get("cand_hash") != locked["cand_hash"]
                or report.get("prereg_hash") != locked["prereg_hash"]):
            raise ReleaseBlocked("Biên bản gate không khớp lock, ứng viên hoặc PREREG")
        source = candidate_lock.candidate_path(workspace, locked["candidate"])
    except ReleaseBlocked:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked(f"Không xác minh được lock hoặc biên bản gate: {exc}") from exc

    registry.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".stage-", dir=registry))
    try:
        candidate = staging / version
        try:
            shutil.copytree(source, candidate, ignore=shutil.ignore_patterns("__pycache__"))
            state = read_json(candidate / "state.json")
            state["memory_sha256"] = file_hash(candidate / "memory.jsonl")
            write_json(candidate / "state.json", state)
        except (OSError, ValueError, TypeError) as exc:
            raise ReleaseBlocked(f"Không chuẩn bị được snapshot ứng viên: {exc}") from exc

        result = smoke(candidate, workspace)
        if not _smoke_ok(result):
            raise ReleaseBlocked(f"Smoke chưa đạt {SMOKE_REQUIRED}/{SMOKE_REQUIRED}: {smoke_label(result)}")

        target = registry / version
        snapshot_hash = tree_hash(candidate)
        if target.exists() or target.is_symlink():
            try:
                same = tree_hash(target) == snapshot_hash
            except ValueError:
                same = False
            if not same:
                raise ReleaseBlocked("versions/v1 đã tồn tại với nội dung khác")
        else:
            candidate.rename(target)
        write_json(registry / f"{version}.sha256.json", {"snapshot_hash": snapshot_hash})
        snapshot(registry, version)  # kiểm lại state, checksum memory và manifest trước khi đổi con trỏ
        atomic_text(registry / "ACTIVE", version + "\n")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {"active": version, "smoke": smoke_label(result), "snapshot_hash": snapshot_hash}


def rollback(to: str, registry_dir: Path) -> dict:
    """Nhận phiên bản đích và thư mục registry, trả biên bản khôi phục.

    snapshot(registry_dir, to) kiểm snapshot và state trước, sau đó
    smoke(đường dẫn snapshot) phải đạt, cuối cùng mới đổi ACTIVE nguyên tử bằng
    atomic_text. registry_dir có thể là bản nháp ngoài versions/, smoke mặc
    định lấy tác vụ từ workspace của lab. Trả active, smoke (chuỗi "3/3"),
    state_restored, state_sha256 (file_hash của state.json), memory_sha256
    (giá trị trong state). Nếu ACTIVE đã đúng đích, không ghi lại con trỏ và
    trả cùng biên bản. Snapshot thiếu, lỗi schema hoặc smoke trượt gây
    ReleaseBlocked. Ví dụ v1 về v0 cho active="v0", state_restored=True.

    Xem docs/GUIDE.md § CP5, docs/CONTRACTS.md § Registry.
    """
    registry_dir = Path(registry_dir)
    path, state = snapshot(registry_dir, to)
    result = smoke(path)
    if not _smoke_ok(result):
        raise ReleaseBlocked(f"Smoke của {to} chưa đạt: {smoke_label(result)}")
    try:
        if _active(registry_dir) != to:
            atomic_text(registry_dir / "ACTIVE", to + "\n")
        restored = _active(registry_dir) == to and state["memory_sha256"] == file_hash(path / "memory.jsonl")
        return {"active": to, "smoke": smoke_label(result), "state_restored": restored,
                "state_sha256": file_hash(path / "state.json"), "memory_sha256": state["memory_sha256"]}
    except OSError as exc:
        raise ReleaseBlocked(f"Không đổi được ACTIVE: {exc}") from exc
