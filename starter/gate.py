# Cho sẵn: TraceRow.from_dict (harness/contracts.py) kiểm schema, kiểu và token
# của một dòng trace. paired_bootstrap_ci (harness/stats.py) cố định cách lấy mẫu.
import math
from collections import Counter

from harness.contracts import TraceRow
from harness.stats import paired_bootstrap_ci

# Sai số dấu phẩy động khi so với ngưỡng (mọi ngưỡng tính cả dấu bằng).
_EPS = 1e-9


class EvidenceError(ValueError):
    pass


def _rows(rows, label: str) -> list[TraceRow]:
    if not isinstance(rows, list) or not rows:
        raise EvidenceError(f"Trace {label} rỗng hoặc không phải danh sách")
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            raise EvidenceError(f"Trace {label} có dòng không phải object")
        try:
            parsed.append(TraceRow.from_dict(row))
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise EvidenceError(f"Trace {label} sai hợp đồng ({row.get('task_id', '?')}): {exc}") from exc
    return parsed


def check_integrity(base: list[dict], cand: list[dict], lock: dict) -> None:
    """Nhận hai trace val và khóa tương ứng, trả None khi bằng chứng hợp lệ.

    lock có tasks (map task_id sang sha256, protected, family), lock_hash,
    base_hash, cand_hash, evaluator_hash, budget_hash. Mọi vi phạm sau, và mọi
    dòng làm TraceRow.from_dict ném lỗi, đều gây EvidenceError:

    1. Mỗi nhánh có đúng tập task_id của lock, không thiếu, trùng hoặc thừa.
    2. split là "val", version là "v0" ở base và "v1" ở cand.
    3. config_hash bằng base_hash hoặc cand_hash theo nhánh; task_hash, family,
       protected khớp mục tác vụ; evaluator_hash, budget_hash, lock_hash khớp.
    4. usage.call_ids là list gồm 1 đến 3 phần tử khác nhau.
    5. Cả hai nhánh cùng một bộ (mode, model, seed, run_id).
    6. pair_order: sắp task_id, cặp thứ i (từ 0) dùng hai số 2i và 2i+1. i chẵn
       thì v0 nhận 2i, i lẻ thì v1 nhận 2i. Ví dụ task a: v0=0, v1=1; task b:
       v1=2, v0=3.

    Ví dụ 39 trong 40 task_id là lỗi, CLI ghi ERROR và thoát 2.

    Xem docs/GUIDE.md § CP4, docs/CONTRACTS.md § Bằng chứng gate.
    """
    if not isinstance(lock, dict):
        raise EvidenceError("Khóa không hợp lệ")
    try:
        tasks = lock["tasks"]
        expected_hash = {"v0": lock["base_hash"], "v1": lock["cand_hash"]}
        evaluator_hash, budget_hash, lock_hash = lock["evaluator_hash"], lock["budget_hash"], lock["lock_hash"]
    except KeyError as exc:
        raise EvidenceError(f"Khóa thiếu trường {exc}") from exc
    if not isinstance(tasks, dict) or not tasks:
        raise EvidenceError("Khóa không có danh sách tác vụ val")

    order = {task_id: i for i, task_id in enumerate(sorted(tasks))}
    identity = None
    for version, rows in (("v0", base), ("v1", cand)):
        parsed = _rows(rows, version)
        counts = Counter(row.task_id for row in parsed)
        duplicated = sorted(task_id for task_id, n in counts.items() if n > 1)
        missing = sorted(set(tasks) - set(counts))
        extra = sorted(set(counts) - set(tasks))
        if duplicated or missing or extra:
            raise EvidenceError(f"Nhánh {version} sai tập tác vụ: thiếu {len(missing)}, trùng {len(duplicated)}, "
                                f"thừa {len(extra)}")
        for row in parsed:
            task = tasks[row.task_id]
            where = f"{version}/{row.task_id}"
            if row.split != "val" or row.version != version:
                raise EvidenceError(f"Sai split hoặc version ở {where}")
            if row.config_hash != expected_hash[version]:
                raise EvidenceError(f"Hash cấu hình khác khóa ở {where}")
            if (not isinstance(task, dict) or row.task_hash != task.get("sha256") or row.family != task.get("family")
                    or row.protected != task.get("protected")):
                raise EvidenceError(f"Tác vụ khác khóa (hash, family hoặc protected) ở {where}")
            if row.evaluator_hash != evaluator_hash or row.budget_hash != budget_hash or row.lock_hash != lock_hash:
                raise EvidenceError(f"Hash evaluator, budget hoặc lock khác khóa ở {where}")
            call_ids = row.usage.get("call_ids")
            if (not isinstance(call_ids, list) or not 1 <= len(call_ids) <= 3
                    or not all(isinstance(item, str) and item for item in call_ids)
                    or len(set(call_ids)) != len(call_ids)):
                raise EvidenceError(f"usage.call_ids không hợp lệ ở {where}")
            current = (row.mode, row.model, row.seed, row.run_id)
            if identity is None:
                identity = current
            elif current != identity:
                raise EvidenceError(f"Hai nhánh khác mode, model, seed hoặc run_id ở {where}")
            i = order[row.task_id]
            first = "v0" if i % 2 == 0 else "v1"
            expected_order = 2 * i if version == first else 2 * i + 1
            if type(row.pair_order) is not int or row.pair_order != expected_order:
                raise EvidenceError(f"Sai pair_order ở {where}")


def paired_table(base, cand, protected: set[str]) -> dict:
    """Nhận hai trace đã kiểm và tập ID protected, trả bảng kết quả ghép cặp.

    Khóa kết quả gồm n11, b, c, n00, c_protected và flips. Ghép theo task_id
    dù thứ tự list khác nhau. Không có cặp đổi kết quả thì flips rỗng.
    Ví dụ 2 cặp từ trượt thành đạt và 1 cặp protected từ đạt thành trượt
    cho b=2, c=1, c_protected=1. Bằng chứng lỗi thuộc check_integrity.

    Xem docs/STATS.md § Bảng ghép cặp.
    """
    after = {row["task_id"]: row for row in cand}
    table = {"n11": 0, "b": 0, "c": 0, "n00": 0, "c_protected": 0, "flips": []}
    for row in sorted(base, key=lambda item: item["task_id"]):
        task_id = row["task_id"]
        if task_id not in after:
            raise EvidenceError(f"Thiếu cặp cho {task_id}")
        before_ok, after_ok = bool(row["passed"]), bool(after[task_id]["passed"])
        if before_ok and after_ok:
            table["n11"] += 1
        elif not before_ok and not after_ok:
            table["n00"] += 1
        else:
            direction = "b" if after_ok else "c"
            is_protected = task_id in protected
            table[direction] += 1
            if direction == "c" and is_protected:
                table["c_protected"] += 1
            table["flips"].append({"task_id": task_id, "family": row.get("family"), "direction": direction,
                                   "protected": is_protected})
    return table


def mcnemar_exact(b: int, c: int) -> float:
    """Nhận số nguyên không âm b, c và trả xác suất McNemar exact hai phía.

    Giá trị nằm trong [0, 1]. Không có cặp bất đồng thì p=1. Đầu vào ngoài
    miền gây ValueError. Ví dụ b=10, c=4 cho p xấp xỉ 0,1796.

    Xem docs/STATS.md § McNemar exact.
    """
    if type(b) is not int or type(c) is not int or b < 0 or c < 0:
        raise ValueError("b và c phải là số nguyên không âm")
    m = b + c
    if m == 0:
        return 1.0
    tail = sum(math.comb(m, i) for i in range(min(b, c) + 1))
    return min(1.0, 2 * tail / 2 ** m)


def _within(value, limit) -> bool:
    return value <= limit + _EPS  # NaN cho False, tức là vi phạm


def decide(stats: dict, prereg: dict) -> tuple[str, list[str]]:
    """Nhận thống kê val hợp lệ và ngưỡng khóa, trả quyết định cùng lý do.

    ACCEPT khi thỏa mọi ngưỡng gate, danh sách lý do khi đó rỗng hoặc chứa
    ghi chú. REJECT trả đúng một chuỗi tiếng Việt cho mỗi ngưỡng bị vi phạm,
    chỉ áp alpha nếu require_significance bật. Giá trị bằng
    ngưỡng được chấp nhận. Ví dụ gain=3 với min_net_gain=4 cho REJECT,
    CLI thoát 1. EvidenceError và ERROR thuộc bước kiểm bằng chứng.

    Xem docs/BENCHMARK.md § Ngưỡng, docs/CONTRACTS.md § Bằng chứng gate.
    """
    reasons = []
    gain = stats["b"] - stats["c"]
    if not gain >= prereg["min_net_gain"] - _EPS:
        reasons.append(f"Tăng ròng b − c = {gain} thấp hơn min_net_gain = {prereg['min_net_gain']}")
    if not _within(stats["c"], prereg["max_broken"]):
        reasons.append(f"Số bài bị làm hỏng c = {stats['c']} vượt max_broken = {prereg['max_broken']}")
    if not _within(stats["c_protected"], prereg["max_protected_broken"]):
        reasons.append(f"Số bài protected bị làm hỏng c_protected = {stats['c_protected']} vượt "
                       f"max_protected_broken = {prereg['max_protected_broken']}")
    if not _within(stats["critical"], prereg["max_critical"]):
        reasons.append(f"Số lỗi chạy nghiêm trọng critical = {stats['critical']} vượt "
                       f"max_critical = {prereg['max_critical']}")
    if not _within(stats["token_increase_pct"], prereg["max_token_increase_pct"]):
        reasons.append(f"Token tăng {stats['token_increase_pct']:.2f} % vượt "
                       f"max_token_increase_pct = {prereg['max_token_increase_pct']} %")
    if prereg["require_significance"] is True and not _within(stats["p_value"], prereg["alpha"]):
        reasons.append(f"p = {stats['p_value']:.4f} lớn hơn alpha = {prereg['alpha']} (require_significance bật)")
    return ("REJECT", reasons) if reasons else ("ACCEPT", [])
