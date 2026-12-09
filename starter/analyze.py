import json
from dataclasses import dataclass
from pathlib import Path


class SplitError(ValueError):
    pass


@dataclass
class Cluster:
    key: str
    task_ids: list[str]
    evidence: list[dict]
    hypothesis: str = ""
    split: str = "dev"


def _require_dev(row) -> None:
    if not isinstance(row, dict) or row.get("split") != "dev":
        raise SplitError("Trace chỉ được chứa dòng thuộc split dev")


def load_dev_trace(path: str) -> list[dict]:
    """Đọc tệp UTF-8 JSONL tại path, trả danh sách object theo thứ tự tệp.

    Bỏ dòng trắng, tệp rỗng cho danh sách rỗng. Một dòng thiếu split hoặc
    có split khác dev làm hỏng cả lượt đọc và gây SplitError. Tệp thiếu gây
    OSError, JSON lỗi gây ValueError. Ví dụ 2 dòng dev và 1 dòng trắng cho 2 row.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Tác vụ và trace.
    """
    text = Path(path).read_text(encoding="utf-8-sig")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        rows.append(json.loads(line))  # json.JSONDecodeError là ValueError
    # Kiểm sau khi đọc hết: một dòng sai split làm hỏng cả lượt đọc.
    for row in rows:
        _require_dev(row)
    return rows


def _failing_events(row: dict) -> list[dict]:
    """Các event test_result thật (đúng object trong trace) đã trượt."""
    events = row.get("events")
    if not isinstance(events, list):
        return []
    return [event for event in events
            if isinstance(event, dict) and event.get("type") == "test_result" and event.get("passed") is False]


def _first_tag(row: dict) -> str | None:
    """Tag lỗi đầu tiên của dòng; nếu dòng không ghi thì lấy từ event trượt đầu tiên."""
    tags = row.get("failed_tags")
    if isinstance(tags, list) and tags and isinstance(tags[0], str) and tags[0]:
        return tags[0]
    for event in _failing_events(row):
        tags = event.get("failed_tags")
        if isinstance(tags, list) and tags and isinstance(tags[0], str) and tags[0]:
            return tags[0]
    return None


def cluster_failures(rows: list[dict], min_size: int = 3) -> list[Cluster]:
    """Nhận trace dev và kích thước cụm tối thiểu, trả các Cluster tất định.

    Cụm dùng khóa family:tag đầu tiên, chỉ gồm tác vụ trượt, tính task_id
    duy nhất. Evidence lưu tối thiểu 2 event test_result thật dưới dạng
    {task_id, split, event}. hypothesis ban đầu rỗng. Loại cụm nhỏ hoặc
    thiếu evidence. Từ chối split khác dev bằng SplitError và min_size < 1
    bằng ValueError. Ví dụ 3 tác vụ cùng họ và tag đủ evidence tạo 1 cụm
    với min_size=3, còn 2 tác vụ tạo 0 cụm.

    Xem docs/GUIDE.md § CP1, docs/CONTRACTS.md § Hàm học viên.
    """
    if type(min_size) is not int or min_size < 1:
        raise ValueError("min_size phải là số nguyên >= 1")
    for row in rows:
        _require_dev(row)

    groups: dict[str, dict] = {}
    for row in rows:
        if row.get("passed") is True:
            continue
        task_id, family = row.get("task_id"), row.get("family")
        tag = _first_tag(row)
        if not isinstance(task_id, str) or not task_id or not isinstance(family, str) or not family or tag is None:
            continue
        group = groups.setdefault(f"{family}:{tag}", {"task_ids": set(), "evidence": []})
        group["task_ids"].add(task_id)
        for event in _failing_events(row):
            group["evidence"].append({"task_id": task_id, "split": "dev", "event": event})

    clusters = []
    for key, group in groups.items():
        if len(group["task_ids"]) < min_size or len(group["evidence"]) < 2:
            continue
        evidence = sorted(group["evidence"], key=lambda item: item["task_id"])  # sort ổn định, giữ thứ tự event
        clusters.append(Cluster(key=key, task_ids=sorted(group["task_ids"]), evidence=evidence))
    # Cụm lớn trước, hòa thì theo khóa: cùng trace luôn ra cùng thứ tự.
    clusters.sort(key=lambda cluster: (-len(cluster.task_ids), cluster.key))
    return clusters
