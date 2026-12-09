# Báo cáo quyết định

## Điều kiện đo

| Mục | Ghi nhận |
|---|---|
| Mode và model thực dùng | `mock` cho toàn bộ dev, propose, val, smoke (0 USD, không gọi mạng). Model ghi trong trace là `qwen/qwen3-coder-30b-a3b-instruct` nhưng phản hồi do mock sinh; seed 2311; cả hai nhánh val cùng mode, model, seed, run_id. Python 3.12.7 trên Windows 11, `.venv` cài từ `requirements.lock`. Ghi chú môi trường: `preflight` báo `task_hashes_ok: false` vì `tools/gen_tasks.py` (tệp frozen, không được sửa) sinh lại tác vụ bằng `write_text` nên ra CRLF trên Windows và chỉ mục sinh lại khác bản LF; đã kiểm riêng: 89/89 tác vụ và test chấm khớp checksum trong `tasks/index.json`, `frozen_ok: true`. Cùng lý do, `tests/test_env.py::test_tasks_hash` và `tests/test_e2e_mock.py` đỏ trên máy này. |
| Lý do chọn ngưỡng trước val | Chốt ở CP2, trước khi có ứng viên và trước mọi lượt val. `min_net_gain = 4`: trên 40 cặp, 4 cặp ròng tương đương +10 pp, đủ lớn để không phải nhiễu của vài bài; nhỏ hơn thì một thay đổi gần như vô tác dụng cũng có thể lọt. `max_broken = 2`: tăng ròng có thể che việc làm hỏng bài khác, nên vẫn giới hạn số bài bị làm hỏng (c) ở mức thấp. `max_protected_broken = 0` và `max_critical = 0`: không chấp nhận làm hỏng bài protected hay lỗi chạy nghiêm trọng. `max_token_increase_pct = 20`: chặn kiểu "cải thiện" bằng cách nhồi context, vẫn chừa chỗ cho 1–3 câu chỉ dẫn. `require_significance = false` (alpha 0,10 chỉ để báo): McNemar trên 40 cặp có lực kiểm định thấp, nên p và CI 90 % luôn được báo cáo nhưng không dùng làm điều kiện cứng. `smoke_required = 3` cố định theo lab. |
| Có dùng ứng viên mẫu hoặc sửa tay không | Không. Ứng viên do `python run.py propose` sinh từ `submission/idea.json` (`used_example: false`, `edited_by_human: false`), chỉ đổi `system_prompt.md`. Trước khi khóa, đã chạy thử chính ứng viên này trên **dev** ở một bản sao tạm (không phải workspace nộp): dev 9/20 → 12/20, Δtoken +6,49 %; chỉ dùng để kiểm dự đoán token, không sửa câu chữ sau đó. Ngoài ra, để kiểm code CP4–CP5 vì `tests/test_e2e_mock.py` không chạy được trên Windows, đã chạy vòng `all --candidate example_v1` trên một bản sao tạm khác (đúng việc test e2e làm); kết quả val của ứng viên mẫu đó (b = 9, c = 1) đã được thấy trước khi khóa ứng viên của tôi — xem phần hạn chế. |

## Bảng từ bằng chứng

Chạy `python run.py report-tables` để sinh bảng sau. Không sửa tay.

<!-- tables:auto -->
| Chỉ số | Kết quả |
|---|---|
| Ứng viên | v1 |
| Tệp thay đổi | system_prompt.md |
| SHA-256 cấu hình v0 | 964ede15b100d6215f1234a16d2165c93deacaf6119de153417ed8f2e63e973c |
| SHA-256 cấu hình ứng viên | 6985af47a1554dd00da48e36a48c56ff44a484c7072bf1a46a44651193c9cfac |
| Cụm dev | chunk:edge_empty (3), dedupe:edge_order (3), moving_average:edge_window (3) |
| Dự đoán Δpass | 12.5 pp |
| Dự đoán Δtoken | 7 % |
| Cùng đạt / cải thiện b / hồi quy c / cùng trượt | 19 / 6 / 1 / 14 |
| Hồi quy protected | 0 |
| Δpass | 12,50 pp |
| McNemar exact p | 0,1250 |
| Khoảng tin cậy 90 % | 2,50 đến 22,50 pp |
| Δtoken | 6,72 % |
| Quyết định | ACCEPT |
| Rollback | v0, smoke 3/3 |
<!-- /tables:auto -->

## Lập luận

| Mục | Phân tích |
|---|---|
| Mỗi câu thêm vào dựa trên bằng chứng dev nào (task_id, bạn thấy gì) | Chỉ thêm một câu: “Chunk helpers must keep the final partial batch and must reject empty input and a nonpositive size by raising ValueError.” Bằng chứng: `dev-chunk-50ce085b3a`, `dev-chunk-5a0b7d48d0`, `dev-chunk-f227677edf`. Cả ba `issue.md` ghi “keep the final partial batch. Reject empty input and nonpositive size”; source dùng `range(0, len(items)-size+1, size)` nên bỏ mất batch cuối; test công khai chỉ kiểm `[3, 1, 4]` với size 2. Trong trace v0, cả ba có event `visible` đạt và event `evaluator` trượt với tag `edge_empty`, tức agent sửa đúng ca được báo nhưng bỏ yêu cầu từ chối input. Prompt v0 có quy tắc riêng cho paginate, parse_ts, round_money, normalize_name, merge_config nhưng không có gì cho chunk. “raising ValueError” là cách tôi hiểu chữ “Reject” theo quy ước Python. Chọn cụm chunk vì ba cụm bằng nhau (3 tác vụ, 3 event) và chunk đứng đầu `failure_clusters.json`, cũng là cụm có hợp đồng ghi rõ nhất. |
| Quyết định là gì, mỗi lý do ứng với ngưỡng nào | **ACCEPT**, mã thoát 0, `reasons` rỗng. Từng ngưỡng: b − c = 6 − 1 = 5 ≥ `min_net_gain` 4; c = 1 ≤ `max_broken` 2; c_protected = 0 ≤ 0; critical = 0 ≤ 0; Δtoken 6,72 % ≤ `max_token_increase_pct` 20 %. `require_significance = false` nên p = 0,125 không phải điều kiện (nếu bật với alpha 0,10 thì sẽ REJECT). Chạy `gate` hai lần ra cùng JSON. Sau đó `release --approve` (smoke 3/3), rồi `rollback-drill` đưa `ACTIVE` về v0 như yêu cầu nộp bài. |
| Δpass và Δtoken: dự đoán so với đo thật | Δpass dự đoán +12,5 pp, đo +12,5 pp (20/40 → 25/40). Trùng số nhưng khác thành phần: tôi kỳ vọng phần lớn mức tăng đến từ chunk, thực tế chunk chỉ đóng góp +7,5 pp (3/5 bài chunk được sửa); +5 pp còn lại là chênh ròng ở các họ mà câu thêm vào không nhắc tới (+3 bài, −1 bài). Δtoken dự đoán +7 %, đo +6,72 % (466,55 → 497,90 token/tác vụ), gần đúng vì câu thêm khoảng 30 token trên khoảng 460 token mỗi tác vụ. Lượt thử trên dev trước khi khóa cho +15 pp và +6,49 %. |
| Bài nào đổi đạt/trượt, thuộc nhóm lỗi nào. Nêu ít nhất một bài bị làm hỏng (c), nếu không có ghi c = 0 | **b = 6.** Đúng mục tiêu: `val-chunk-09ac7d7dec`, `val-chunk-3877a78313`, `val-chunk-aca6163b3d` (chunk, `edge_empty` → đạt). Ngoài mục tiêu: `val-merge-config-ab1d9cd77f` (`edge_none`), `val-normalize-name-9e8f1ddaab` (`edge_unicode`), `val-parse-ts-8ddd7cdd5c` (`edge_tz`); câu thêm vào không nói gì về các họ này nên nhiều khả năng đây là dao động do prompt đổi, không phải tác động thật. **c = 1:** `val-paginate-cc75e65985` (paginate, không protected) từ đạt thành trượt với tag `edge_bounds`; câu mới không liên quan đến phân trang, nên đây là tác dụng phụ hoặc nhiễu của việc đổi prompt. Lượt thử trên dev cũng có một bài bị làm hỏng ở họ khác (`dev-parse-ts-fb5cc46f29`), cho thấy mỗi lần đổi prompt có thể làm hỏng ngẫu nhiên khoảng một bài. Còn trượt: `val-chunk-0cb759c88b`, `val-chunk-89d0ae5397` vẫn `edge_empty`; dedupe và moving_average 0/5 ở cả hai bản vì không được nhắm tới. |
| Val còn hạn chế gì (ít mẫu, thiên lệch khi chọn ứng viên) | Chỉ 40 cặp, mỗi họ 5 bài, nên một cặp bằng 2,5 pp; CI 90 % [2,5; 22,5] pp rất rộng và p = 0,125 chưa có ý nghĩa ở alpha 0,10. Một nửa số b (3/6) nằm ở họ không được nhắm tới, nên mức tăng thật do câu mới có thể chỉ khoảng +7,5 pp. Biên an toàn mỏng: tăng ròng 5, chỉ hơn ngưỡng 1 cặp. Chỉ một lượt đo với một seed; theo BENCHMARK, ở mode live b của cùng một ứng viên dao động 2–4. Thiên lệch khi chọn: cụm và câu chữ được chọn sau khi xem dev, và kết quả val của ứng viên mẫu (cùng cụm chunk) đã được thấy trong lượt kiểm e2e trước khi khóa, nên val không còn hoàn toàn độc lập với lựa chọn. Chỉ có một ứng viên được khóa và đo trên val, không thử nhiều lần rồi chọn bản tốt nhất. |
| Held-out so với val, chưa có thì ghi CHƯA ĐO | **CHƯA ĐO.** Giảng viên đo held-out sau freeze (commit trong `results/FREEZE.json`) trên cả v0 và ứng viên đã khóa. |
| Bước tiếp theo và cách kiểm chứng | Gate là ACCEPT nhưng bằng chứng yếu (p = 0,125, một nửa mức tăng ngoài mục tiêu), nên chỉ coi là release có điều kiện: (1) chờ held-out; nếu held-out không còn mức tăng ở chunk hoặc lộ thêm hồi quy paginate thì rollback về v0, cơ chế đã diễn tập 3/3. (2) Vòng sau nhắm `dedupe:edge_order` hoặc `moving_average:edge_window` (0/5 ở cả hai bản), mỗi vòng một thay đổi, phân tích và thử trên dev, khóa trước rồi mới đo theo cặp trên tập chưa dùng (val_b/held-out) để tránh dùng lại val. (3) Nếu gate đã REJECT thì giữ `ACTIVE` ở v0, không sửa ứng viên đã khóa. Khi đó đọc lại các bài c trên dev theo họ lỗi, viết câu chỉ dẫn hẹp hơn cho đúng họ, tạo ứng viên mới với lock mới và PREREG giữ nguyên. |

## Phần mở rộng (S2, S6)

Đo trong bản sao workspace riêng, mode `mock`, không đụng bằng chứng core đã khóa và không ghi vào `results/llm_usage.jsonl` của core.

| Mục | Kết quả |
|---|---|
| S2 · 5 ứng viên trên val (v0 20/40) | `s2_c1` (= ứng viên core) 25/40 · `s2_c2` dedupe 25/40 (c = 4) · `s2_c3` moving_average 17/40 (c = 7) · `s2_c4` cả ba câu 30/40 · `s2_c5` quy tắc chunk dạng skill 21/40. Chi tiết: `results/s2_search.json`, trace trong `results/s2/` |
| S2 · Quy tắc chọn và kiểm lại | Chọn điểm val cao nhất (ghi trước khi đo) → `s2_c4`. Trên val_b: 15/20 so với v0 7/20, nên lần này không thấy lạc quan do chọn; mô phỏng `tools/winners_curse.py` cho kỳ vọng 69,0 % khi tỷ lệ thật là 60 % (+9 pp). Tuy vậy `s2_c4` tăng token +26,99 %, vượt ngưỡng 20 % đã khóa: chọn theo điểm val đơn thuần bỏ qua ràng buộc chi phí. Trong 5 bản, chỉ `s2_c1` thỏa toàn bộ PREREG; đo thêm sau khi chọn (không dùng để chọn) cho `s2_c1` 13/20 trên val_b. |
| S6 · Độ ổn định val, 3 lượt | Ba workspace mới, cache trống: v0 20/40 và v1 25/40 ở cả ba lượt. pass@3 = pass^3 = 0,625 (v1) và 0,50 (v0), không có bài dao động vì mock tất định; muốn đo thật phải chạy live. Drift minh họa 94 → 91 → 84 → 79 % cảnh báo tuần 3 và 4 (ngưỡng 85 %). Chi tiết: `results/s6_reliability.json`, trace trong `results/s6/` |
