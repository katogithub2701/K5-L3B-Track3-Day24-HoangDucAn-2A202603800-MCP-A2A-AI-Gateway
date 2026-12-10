# Báo cáo Day 24 · Track 3 · Hoàng Đức An · 2A202603800

Fork: https://github.com/katogithub2701/K5-L3B-Track3-Day24-HoangDucAn-2A202603800-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `109f775`

Với bộ `solve_case()` hiện tại có tổng `requests = 457` (trên 100 case) và `RetryPolicy` mặc định trong `src/student_agent/resilience.py` (`max_attempts = 3`, tức tối đa 1 lần gọi đầu + 2 lần retry cho mỗi request; lỗi 503 được phân loại `TRANSIENT` và thử lại với exponential backoff + jitter):

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 (`p = 0`), mọi request thành công ngay lần gọi đầu tiên nên không có retry và không có case nào rơi vào fallback. |
| `fault=0.05` | `~24` (khoảng 18–30) | `0` (hoặc tối đa `1`) | Xác suất mỗi lần gọi lỗi 503 là `p = 0.05`. Với 457 request và tối đa 2 retry/request, kỳ vọng số lần retry khoảng `457 * (p + p^2) ≈ 24`. Xác suất một request trượt cả 3 lần là `0.05^3 = 0.000125` (kỳ vọng `457 * 0.000125 ≈ 0.057` request), nên `RetryPolicy` gần như che hết lỗi, `fallback_cases ≈ 0`. |
| `fault=0.2` | `~110` (khoảng 95–125) | `~3–4` | Khi `p = 0.2`, kỳ vọng số retry tăng lên `457 * (0.2 + 0.2^2) ≈ 110`. Xác suất một request hỏng cả 3 lần thử là `0.2^3 = 0.008` (`457 * 0.008 ≈ 3.66` request vượt quá `max_attempts = 3`), khiến `gateway.call(...)` ném `GatewayError(transient)` và CLI hạ cấp khoảng 3–4 case về `insufficient_evidence` fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: thực tế `retries = 0`, `fallback_cases = 0`, khớp hoàn toàn dự đoán.
- Ở `fault=0.05`: thực tế `retries = 30`, `fallback_cases = 0`, nằm đúng biên trên khoảng dự đoán (18–30) do dao động ngẫu nhiên của quá trình Bernoulli với `p = 0.05`.
- Ở `fault=0.2`: thực tế `retries = 126` và `fallback_cases = 6` (nhiều hơn mức kỳ vọng ~110 retry và ~3–4 fallback). Nguyên nhân:
  1. Do biến động ngẫu nhiên trên 444–457 request ở `p = 0.2`, số chuỗi 3 lỗi liên tiếp rơi vào 6 request (`failures = 6`), kéo theo số lần retry tăng lên 126.
  2. Khi một request đầu (như `get_order` hoặc `get_order_items`) thất bại cả 3 lần và ném `GatewayError`, case đó dừng sớm nên không gọi tiếp các tool phía sau (`requests` giảm từ `457` xuống `444`).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `4f455c0593bc` | `457` | `457` | `0` | `0` | `0` |
| `fault=0.05` | `4f455c0593bc` | `457` | `487` | `30` | `0` | `0` |
| `fault=0.2` | `4f455c0593bc` | `444` | `570` | `126` | `6` | `6` |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Với `max_attempts = 3`, cơ chế retry che kín hoàn toàn lỗi ở mức `fault=0.05` (`retries = 30`, `failures = 0`, `fallback_cases = 0` trên `requests = 457`). Khi tăng lên `fault=0.2`, retry không còn che hết được lỗi: xuất hiện `failures = 6` và `fallback_cases = 6` trên `requests = 444`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi lần `ResilientGateway` gặp lỗi 503 (`TRANSIENT`), nó giữ nguyên 1 logical `requests` nhưng gửi thêm lời gọi HTTP thực tế tới server (`server_calls = requests + retries`):
  - Ở `fault=0`: `server_calls (457) - requests (457) = 0 = retries (0)`.
  - Ở `fault=0.05`: `server_calls (487) - requests (457) = 30 = retries (30)` (tăng 6,56%).
  - Ở `fault=0.2`: `server_calls (570) - requests (444) = 126 = retries (126)` (tăng 28,38%).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở `fault=0.2` có `6` case bị `failures = 6` khi một tool call vượt quá 3 lần thử (`GatewayError(transient)`). `solve_case` dừng sớm (khiến tổng `requests` giảm 13 lượt so với `457` ở `fault=0`), và CLI (`fallback.py`) ghi kết luận an toàn `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0.0` thay vì đoán dữ liệu. Do đó, các case này không thể kết luận đúng nghiệp vụ (và bị 0 điểm phần nghiệp vụ nếu nộp nhầm bản chạy `fault=0.2`).

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:
- Ở kịch bản `server_503_twice`, hệ `naive` gọi `get_order` 1 lần, gặp `RuntimeError: ... 503 service unavailable` và `CRASH` ngay lập tức. Trong `src/student_agent/resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` và `"unavailable"` thuộc `TRANSIENT_MARKERS` → `ErrorKind.TRANSIENT`, sau đó `RetryPolicy` (`max_attempts=3`, exponential backoff + jitter) tự động thử lại thêm 2 lần (`retry = 2`, `calls = 4`) nên hệ `resilient` vượt qua lỗi tạm thời và kết thúc `OK`.
- Ngoài ra ở kịch bản `duplicate_calls`, `naive` gửi tới `5` lời gọi thừa, còn `ResilientGateway` dùng `idempotency_key(case_id, tool_name, arguments)` để cache kết quả và gộp in-flight call (`dedup = 3`, chỉ còn `2` server calls).

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách:** `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Agent & tool:** `coordinator` giao `order-agent` gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")`. Server trả về `data.found = false` kèm `warnings: ["entity not found in source system"]` và `evidence_ref = "ev_MOCK_mcB5PTw7JxbbHtwc0lB1Yp6LPEF6xGtq"`.
- **Kết luận & confidence:** `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.3`, `cause_code = "ORDER_NOT_FOUND"`, `recommended_refund_brl = 0.0`. Dù `found=false`, `evidence_ref` này vẫn là bằng chứng hợp lệ chứng minh đơn không tồn tại trong hệ thống nguồn, nên `order-agent` dừng sớm thay vì gọi tiếp hay suy đoán.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách:** `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Agent & tool:** `order-agent` gọi `get_order`, `get_order_items`; `payment-agent` gọi `get_payments`; `shipment-agent` gọi `get_shipment` (trả về `carrier_id = "carrier_loggi"`). Khi đối chiếu, `order.order_delivered_customer_date` khác với `shipment.delivered_at`. `policy-agent` được gọi thêm `get_policy(topic="data_sources")` và `get_policy(topic="late_delivery")`. Toàn bộ 6 `evidence_ref` (`ev_MOCK_wqRPGQ15FcbLMrn48f2SGvM85Mx_diUV`, `ev_MOCK_Wxh4-j3_3GKve9ibUikjAR0GiMACLifl`, `ev_MOCK_Exk5MdBk2Ohzac2G-8Ock8vnRH4lmSc4`, `ev_MOCK_4Ga6McYv4Xj8rvhh0JR2FA6YFC0zCrEt`, `ev_MOCK_G51g9eRik9bp-IdTEcuZ1AySbRcguPnx`, `ev_MOCK_JuiGnb3MH7xzYWp2s0YMsyNmWw0vTkF3`) đều được ghi nhận.
- **Kết luận & confidence:** Theo `get_policy("data_sources")`, `shipment` là nguồn chuẩn nên ghi `data_conflicts` với `selected_source = "shipment"`, `resolution_code = "AUTHORITATIVE_CARRIER_TRACKING"`. Kết luận `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, hoàn tiền vận chuyển `recommended_refund_brl = 14.1` BRL, `confidence = 0.95`.

### 3.3 Một case bạn làm sai hoặc không chắc: `L3A_MOCK_015`

- **Lời khách:** `"Order 057e837e50171189a915cb17d4621e9f arrived 1 days late. I want compensation."`
- **Agent & tool:** `order-agent` (`get_order`, `get_order_items`), `payment-agent` (`get_payments`), `shipment-agent` (`get_shipment`), `policy-agent` (`get_policy(topic="late_delivery")`), trích dẫn 5 `evidence_ref` (`ev_MOCK_85oAJpR9YuLKOIZkTQPyQ8jXA-wE8qQx`, `ev_MOCK_M2tmEcGo-6VYUOivsL1rRZFTaAp9xBjk`, `ev_MOCK_DpHmssYz6gg8mGdK8S9inKNuSRLlY-Ah`, `ev_MOCK_Q52BOAxk2QuV0LATrSte8QOZE2SuVTKV`, `ev_MOCK_xXLjk3okfZyrx7mR1TqIOrUKKVrL5V0v`).
- **Vì sao dễ nhầm / không chắc và cách xử lý:** Đơn này chỉ trễ **1 ngày lịch** (`delivered_at = 2017-09-19` so với `estimated_delivery_date = 2017-09-18`) và mốc bàn giao `handed_to_carrier_at = 2017-09-01 19:30:06` so với `shipping_limit_date = 2017-08-31 03:05:52`. Nếu xử lý thiếu cẩn thận (chỉ so ngày mà bỏ qua giờ khi kiểm tra `handed_to_carrier_at` với `shipping_limit_date`, hoặc ngược lại so cả giờ khi kiểm tra ngày giao trễ), rất dễ phân loại nhầm giữa `late_delivery_seller`, `late_delivery_logistics` và `unsupported_claim`. Cách khắc phục đã áp dụng trong `workflow.py`: tách riêng `_calendar_day()` để kiểm tra trễ giao theo ngày lịch và `_parse_ts()` để so sánh timestamp đầy đủ cho trách nhiệm bàn giao của seller (`late_delivery_seller`, `recommended_refund_brl = 15.1` BRL, `confidence = 0.95`).

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các tình huống như `duplicate_charge`, `payment_mismatch`, `refund_pending`, `refund_failed` và xung đột nguồn là dữ liệu sinh bổ sung chứ không phản ánh tỷ lệ sự cố thực tế của sàn Olist; do đó không thể suy diễn tần suất lỗi hay hiệu năng vận hành ngoài thực tế từ phân bố 100 case này. |
| Lời khiếu nại sinh từ mẫu câu | Tin nhắn tiếng Anh theo mẫu câu cố định giúp rule-based hoạt động ổn định, nhưng nếu triển khai với tin nhắn khách hàng thật (đa ngôn ngữ, mơ hồ, viết tắt, nhiều ý trong một câu) thì độ chính xác phân loại ý định ban đầu sẽ giảm mạnh nếu không có lớp NLP/LLM. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 được tiêm độc lập trên từng request tại localhost không có độ trễ mạng thật, không có lỗi tương quan theo cụm thời gian (correlated outage) hay rate-limit theo cửa sổ thời gian; vì vậy tỷ lệ sống sót của `RetryPolicy` (`max_attempts=3`) trong bài chỉ phản ánh điều kiện lỗi độc lập trong lab. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá theo bộ nhãn và quy tắc cố định (`primary_issue`, `refund_lines`, `evidence_refs`) chứ không phản ánh mức độ hài lòng của khách hàng thật hoặc các trường hợp ngoại lệ cần phán quyết linh hoạt của nhân viên CSKH. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Công cụ AI:** Sử dụng trợ lý AI trong IDE để hỗ trợ rà soát cấu trúc dự án, thiết kế và hoàn thiện hàm `solve_case()` cùng các agent/verifier trong `src/student_agent/workflow.py`, kiểm tra số liệu thực nghiệm và soạn thảo khung `ARCHITECTURE.md` cùng báo cáo cá nhân (toàn bộ code và số đo đã được kiểm chứng trực tiếp qua `day24 run`, `day24 validate`, `day24 simulate`).
- **Tài liệu đã đọc:** `README.md`, `CHECKPOINTS.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`, `contracts/schemas/l3a-output-v2.schema.json`.
- **Người đã trao đổi:** Làm bài cá nhân độc lập.

## 6. Bonus (nếu làm)

Không làm phần bonus.
