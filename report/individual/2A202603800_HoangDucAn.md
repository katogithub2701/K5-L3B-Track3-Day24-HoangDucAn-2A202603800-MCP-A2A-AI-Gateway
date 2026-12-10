# Báo cáo Day 24 · Track 3 · Hoàng Đức An · 2A202603800

Fork: https://github.com/katogithub2701/K5-L3B-Track3-Day24-HoangDucAn-2A202603800-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

Với bộ `solve_case()` hiện tại có tổng `requests = 457` (trên 100 case) và `RetryPolicy` mặc định trong `src/student_agent/resilience.py` (`max_attempts = 3`, tức tối đa 1 lần gọi đầu + 2 lần retry cho mỗi request; lỗi 503 được phân loại `TRANSIENT` và thử lại với exponential backoff + jitter):

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | `0` | `0` | Server không tiêm lỗi 503 (`p = 0`), mọi request thành công ngay lần gọi đầu tiên nên không có retry và không có case nào rơi vào fallback. |
| `fault=0.05` | `~24` (khoảng 18–30) | `0` (hoặc tối đa `1`) | Xác suất mỗi lần gọi lỗi 503 là `p = 0.05`. Với 457 request và tối đa 2 retry/request, kỳ vọng số lần retry khoảng `457 * (p + p^2) ≈ 24`. Xác suất một request trượt cả 3 lần là `0.05^3 = 0.000125` (kỳ vọng `457 * 0.000125 ≈ 0.057` request), nên `RetryPolicy` gần như che hết lỗi, `fallback_cases ≈ 0`. |
| `fault=0.2` | `~110` (khoảng 95–125) | `~3–4` | Khi `p = 0.2`, kỳ vọng số retry tăng lên `457 * (0.2 + 0.2^2) ≈ 110`. Xác suất một request hỏng cả 3 lần thử là `0.2^3 = 0.008` (`457 * 0.008 ≈ 3.66` request vượt quá `max_attempts = 3`), khiến `gateway.call(...)` ném `GatewayError(transient)` và CLI hạ cấp khoảng 3–4 case về `insufficient_evidence` fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
