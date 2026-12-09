import json
import math
import re
import shutil
import tempfile
from pathlib import Path

# Cho sẵn trong harness/proposals.py: schema Proposal, bộ đọc JSON nghiêm ngặt và
# hàm ghi diff cùng metadata. Nên đọc trước khi viết hai hàm bên dưới.
from harness.proposals import Proposal, parse_proposal, write_candidate_record

# Chỉ dẫn cho model (mode live). Không chứa dữ liệu val, ngưỡng hay thông tin của bộ chấm.
SYSTEM_PROMPT = """You improve the configuration of a Python bugfix agent.
The user message is JSON with: split (always "dev"), cards (recurring failure clusters
observed on development tasks: key "family:tag", count of tasks, summarized test events),
and config (the current agent files: system_prompt.md, skills/*.md, memory.jsonl).

Propose exactly ONE change that targets the first card's failure cause.
Reply with exactly one JSON object and nothing else, with these keys:
  change_type: "edit_prompt" (content replaces system_prompt.md entirely),
               "add_skill" (content is a new Markdown file skills/<name>.md), or
               "add_memory" (content is 1 to 5 JSON object lines appended to memory.jsonl)
  target_file: "system_prompt.md", "skills/<name>.md" or "memory.jsonl" to match change_type
  content: the new file content as described above
  target_cluster: the card key you target
  hypothesis: one sentence on why the agent fails this cluster
  predicted_delta_pp: number, expected change in pass rate (percentage points)
  predicted_token_change_pct: number, expected change in tokens per task (percent)
Rules: keep the change short and specific to the failing family; state the contract the
issue asks for (inputs to reject, order to keep, boundaries to respect); never tell the
agent to skip, weaken, delete or edit tests; do not mention task identifiers, grading files
or measurement settings; keep every existing instruction that other families rely on."""

_SKILL = re.compile(r"skills/[\w-]+\.md")
_EVENT_FIELDS = ("suite", "passed", "attempt", "failed_tags")


def _require_dev(cluster) -> None:
    if not isinstance(cluster, dict) or cluster.get("split") != "dev":
        raise ValueError("Proposer chỉ nhận cụm lỗi từ split dev")
    for item in cluster.get("evidence") or []:
        if not isinstance(item, dict) or item.get("split", "dev") != "dev":
            raise ValueError("Evidence của cụm phải đến từ split dev")


def _summarize(cluster: dict) -> dict:
    events = []
    for item in cluster.get("evidence") or []:
        event = item.get("event") if isinstance(item, dict) else None
        if isinstance(event, dict):
            events.append({key: event[key] for key in _EVENT_FIELDS if key in event})
    task_ids = cluster.get("task_ids") or []
    return {"key": cluster.get("key"), "count": len(task_ids), "events": events}


def _config(config_dir: Path) -> dict:
    config_dir = Path(config_dir)
    files = {}
    prompt = config_dir / "system_prompt.md"
    if prompt.is_file():
        files["system_prompt.md"] = prompt.read_text(encoding="utf-8")
    skills = config_dir / "skills"
    if skills.is_dir():
        for path in sorted(skills.glob("*.md")):
            if path.is_file() and not path.is_symlink():
                files["skills/" + path.name] = path.read_text(encoding="utf-8")
    memory = config_dir / "memory.jsonl"
    if memory.is_file():
        files["memory.jsonl"] = memory.read_text(encoding="utf-8")
    return files


def build_reflection_prompt(clusters: list[dict], config_dir: Path, max_cards: int = 3) -> list[dict]:
    """Nhận các cụm dev và snapshot v0, trả messages chứa role và content.

    Message cuối có content là chuỗi JSON với 3 khóa split ("dev"), cards và
    config. Card lấy từ các cụm đầu danh sách theo đúng thứ tự nhận vào, tối
    đa min(3, max_cards) và không âm. Mỗi card có key, count (len task_ids) và
    events tóm tắt từ dev (chỉ giữ suite, passed, attempt, failed_tags).
    config ánh xạ đường dẫn tương đối (system_prompt.md, skills/*.md,
    memory.jsonl) sang nội dung của snapshot. Không gửi nội dung test hoặc
    metadata riêng của evaluator. Từ chối cụm ngoài dev
    bằng ValueError. Ví dụ 5 cụm dev với max_cards=9 cho tối đa 3 card.

    Xem docs/GUIDE.md § CP3, docs/CONTRACTS.md § Proposer.
    """
    for cluster in clusters:
        _require_dev(cluster)
    limit = max(0, min(3, int(max_cards)))
    cards = [_summarize(cluster) for cluster in clusters[:limit]]
    payload = {"split": "dev", "cards": cards, "config": _config(config_dir)}
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)},
    ]


def _validate(proposal: Proposal) -> None:
    kind, target = proposal.change_type, proposal.target_file
    allowed = {"edit_prompt": target == "system_prompt.md", "add_memory": target == "memory.jsonl",
               "add_skill": isinstance(target, str) and _SKILL.fullmatch(target) is not None}
    if not allowed.get(kind):
        raise ValueError("Loại thay đổi hoặc tệp đích ngoài bề mặt cho phép")
    if not isinstance(proposal.content, str) or not proposal.content.strip():
        raise ValueError("Thay đổi rỗng")
    for value in (proposal.predicted_delta_pp, proposal.predicted_token_change_pct):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("Dự đoán phải là số hữu hạn")


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n") == b.replace("\r\n", "\n")


def make_candidate(proposal: Proposal, base_dir: Path, out_dir: Path) -> Path:
    """Áp Proposal lên bản sao snapshot base_dir và trả đường dẫn out_dir.

    Tạo đúng 1 thay đổi cấu hình, rồi gọi write_candidate_record(out_dir,
    proposal, before, after) với nội dung trước và sau của target_file để ghi
    diff cạnh out_dir và results/candidate.json. edit_prompt và add_skill thay
    hoặc tạo cả tệp, add_memory nối vào cuối memory.jsonl. Không sửa
    state.json: checksum memory do bước release tính lại, sửa ở đây sẽ thành
    tệp đổi thứ hai và bị guard từ chối. Giữ nguyên các tệp khác. Từ chối ghi đè thư mục
    ứng viên, skill trùng và thay đổi rỗng bằng ValueError. Lỗi đọc hoặc ghi
    có thể gây OSError. Ví dụ nối 3 dòng memory chỉ đổi 1 tệp và sinh 1 diff.

    Xem docs/GUIDE.md § CP3, docs/CONTRACTS.md § Proposer.
    """
    base_dir, out_dir = Path(base_dir), Path(out_dir)
    if out_dir.exists() or out_dir.is_symlink():
        raise ValueError("Thư mục ứng viên đã tồn tại, không ghi đè")
    _validate(proposal)

    target = base_dir / proposal.target_file
    if proposal.change_type == "edit_prompt":
        before = target.read_text(encoding="utf-8")
        after = proposal.content
        if _same(before, after):
            raise ValueError("Thay đổi rỗng: prompt mới giống prompt cũ")
    elif proposal.change_type == "add_skill":
        skills = base_dir / "skills"
        existing = {path.name.casefold() for path in skills.iterdir()} if skills.is_dir() else set()
        if target.exists() or Path(proposal.target_file).name.casefold() in existing:
            raise ValueError("Skill đã tồn tại")
        before, after = "", proposal.content
    else:  # add_memory
        lines = [line.strip() for line in proposal.content.strip().splitlines() if line.strip()]
        if not 1 <= len(lines) <= 5:
            raise ValueError("Memory cần từ 1 đến 5 đối tượng JSON")
        for line in lines:
            if not isinstance(json.loads(line), dict):
                raise ValueError("Mỗi dòng memory phải là một object JSON")
        before = target.read_text(encoding="utf-8") if target.is_file() else ""
        prefix = before if not before or before.endswith("\n") else before + "\n"
        after = prefix + "\n".join(lines) + "\n"

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".stage-", dir=out_dir.parent))
    try:
        snapshot = staging / out_dir.name
        shutil.copytree(base_dir, snapshot, ignore=shutil.ignore_patterns("__pycache__"))
        destination = snapshot / proposal.target_file
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(after.encode("utf-8"))
        snapshot.rename(out_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    write_candidate_record(out_dir, proposal, before, after)
    return out_dir
