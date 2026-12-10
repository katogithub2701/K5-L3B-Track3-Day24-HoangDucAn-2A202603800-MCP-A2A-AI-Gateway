# Architecture Record · Day 24 · Track 3

## 1. System overview

Hệ thống thực hiện điều tra khiếu nại thương mại điện tử theo mô hình **Coordinator + Specialist Agents + Verifier**, trong đó mọi dữ liệu nghiệp vụ đều được truy xuất qua **MCP Evidence Gateway** (`ResilientGateway`), không đọc trực tiếp file dữ liệu nội bộ của server.

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (workflow.py: solve_case)
   ├── task_assigned ──▶ Order/Item Agent ──(MCP: get_order, get_order_items)──▶ ResilientGateway
   ├── task_assigned ──▶ Payment Agent    ──(MCP: get_payments)────────────────▶ ResilientGateway
   ├── task_assigned ──▶ Refund Agent     ──(MCP: get_refunds)─────────────────▶ ResilientGateway
   ├── task_assigned ──▶ Shipment Agent   ──(MCP: get_shipment)────────────────▶ ResilientGateway
   └── task_assigned ──▶ Policy Agent     ──(MCP: get_policy)──────────────────▶ ResilientGateway
   │
   ▼ (handoff + evidence_refs + draft output)
Verifier (_verify_and_finalize) ──▶ verification_completed ──▶ outputs/<case_id>.json & traces/
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Khởi tạo `_TraceHelper`, kiểm tra `order_id`, phân công lần lượt các specialist agent, tổng hợp kết quả và chuyển sang verifier | `task_assigned` cho các agent, chuyển draft output cho `verifier` |
| `order-agent` | `case_id`, `order_id` | Gọi `get_order` và `get_order_items`; kiểm tra đơn có tồn tại (`found`), trích xuất `order_status`, `item_ids`, `seller_ids`, `items_total`, `freight_total` | `tool_result_consumed`, `handoff` (`ORDER_NOT_FOUND` hoặc `ORDER_FOUND`) |
| `payment-agent` | `case_id`, `order_id` | Gọi `get_payments`; tổng hợp các giao dịch `captured`, tính `total_captured`, thu thập `payment_references` | `tool_result_consumed`, `handoff` (`PAYMENTS_CHECKED`) |
| `refund-agent` | `case_id`, `order_id` | Gọi `get_refunds` khi đơn `canceled`/`unavailable` hoặc lời khai nhắc đến hoàn tiền; phân loại `failed` / `pending` | `tool_result_consumed`, `handoff` (`REFUNDS_FOUND` hoặc `NO_REFUNDS`) |
| `shipment-agent` | `case_id`, `order_id` | Gọi `get_shipment`; kiểm tra `found`, lấy `shipment_id`, `carrier_id`, `handed_to_carrier_at`, `estimated_delivery_date`, `delivered_at` | `tool_result_consumed`, `handoff` (`SHIPMENT_NOT_FOUND` hoặc `SHIPMENT_FOUND`) |
| `policy-agent` | `case_id`, `topic` (`refund`, `payments`, `refund_sla`, `late_delivery`, `data_sources`) | Gọi `get_policy(topic)` để lấy luật nghiệp vụ chuẩn và quy tắc giải quyết xung đột nguồn | `tool_result_consumed`, `policy_decided`, `handoff` (`POLICY_APPLIED` / `CONFLICT_RESOLVED`) |
| `verifier` | Draft output + danh sách `consumed_refs` | Kiểm tra chéo bất biến (provenance, tổng tiền hoàn, trạng thái/hành động, ngưỡng confidence); không gọi MCP tool | `verification_completed` (`PASS` hoặc mã hạ cấp `DOWNGRADED_*`) |

Quyền gọi tool được giới hạn chặt theo miền: mỗi specialist chỉ gọi đúng các tool `get_*` thuộc miền mình; `coordinator` và `verifier` không gọi MCP tool trực tiếp.

## 3. Giao tiếp giữa các agent

- **Message envelope & correlation:** Mọi lời gọi đều gắn `case_id` từ `case["case_id"]`. `ResilientGateway` tính `idempotency_key(case_id, tool_name, arguments)` nên dữ liệu và cache không bao giờ rò rỉ chéo giữa các case.
- **Điều kiện handoff:**
  - Nếu thiếu `order_id` hoặc `get_order` trả `found=false`: dừng sớm và kết luận `insufficient_evidence` (không gọi tiếp payment/shipment/refund).
  - Nếu đơn `canceled`/`unavailable` hoặc có dấu hiệu `refund`: kích hoạt `refund-agent` → `policy-agent` (`refund_sla` hoặc `refund`).
  - Nếu có nhiều giao dịch `captured` hoặc `total_captured > items_total + 0.01`: kích hoạt `policy-agent` (`payments`).
  - Các đơn còn lại đi qua `shipment-agent` → kiểm tra xung đột ngày giao → `policy-agent` (`data_sources`, `late_delivery`).
- **Chống vòng lặp & timeout:** Luồng thực thi là DAG tuyến tính (không có chu trình gọi lại giữa các agent); mỗi lời gọi MCP chịu giới hạn `call_timeout = 60.0s` và `max_attempts = 3` trong `RetryPolicy`. Trace chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name`, `evidence_refs`, tuyệt đối không ghi prompt hay chain-of-thought.

## 4. Evidence lifecycle

1. **Validate response:** `EvidenceGateway.call` xác thực mọi response từ MCP server theo `contracts/schemas/mcp-evidence-response-v1.schema.json` (`schema_version`, `evidence_ref`, `result_hash`, `domain`, `data`).
2. **Consume & ghi trace:** Ngay khi nhận được kết quả hợp lệ, agent gọi `_TraceHelper.consumed(actor, tool_name, evidence)` để ghi sự kiện `tool_result_consumed` kèm `[evidence_ref]` và lưu vào `consumed_refs` của riêng case đó.
3. **Map vào output:** Mọi `evidence_ref` đưa vào `output["evidence_refs"]` đều bắt buộc phải nằm trong `consumed_refs` của chính case đang xử lý; `day24 package` trích xuất audit tương ứng từ `mock-data/audit.jsonl` theo key `MCP_API_KEY`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần (`max_attempts=3`), exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter `±25%`, `call_timeout=60s` (`resilience.py`) | Hết lần retry thì raise `GatewayError(transient)`, CLI ghi output `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key; nếu server trả `data.found=false` thì vẫn có `evidence_ref` hợp lệ | Trích dẫn chính `evidence_ref` có `found=false` và kết luận `insufficient_evidence` | `tool_result_consumed`, `handoff` (`ORDER_NOT_FOUND` / `SHIPMENT_NOT_FOUND`) |
| Response sai evidence contract | Không | Raise `GatewayError(invalid_response)`, CLI fallback `insufficient_evidence`, không dùng dữ liệu hỏng | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống dùng rule-based logic trong `workflow.py` (không phụ thuộc LLM) | Không trace prompt |
| Source conflict | Không | Khi `order.order_delivered_customer_date != shipment.delivered_at`, gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn và ghi vào `data_conflicts` | `policy_decided` (`CARRIER_TRACKING_AUTHORITATIVE`), `handoff` (`CONFLICT_RESOLVED`) |
| Invalid specialist result | Không | Verifier kiểm tra các bất biến (thiếu `evidence_refs`, `no_action` nhưng có tiền hoàn, `action_required` thiếu `resolution_actions`), tự động hạ cấp về `needs_investigation` với confidence thấp | `verification_completed` (`DOWNGRADED_*`) |

## 6. Verification invariants

Trước khi trả output cho CLI, `_verify_and_finalize` kiểm tra 6 bất biến:
1. **Evidence ownership & linkage:** Lọc `output["evidence_refs"]` chỉ giữ lại các ref thực sự nằm trong `tracer.consumed_refs` của case hiện tại; nếu rỗng thì hạ cấp về `insufficient_evidence` (`confidence = 0.2`, `refund = 0.0`).
2. **Money totals:** Tính lại `recommended_refund_brl = round(sum(line["amount_brl"] for line in refund_lines), 2)` để đảm bảo khớp tuyệt đối với tổng từng dòng.
3. **Insufficient evidence consistency:** Nếu `primary_issue == "insufficient_evidence"`, ép `case_status = "needs_investigation"`, `confidence <= 0.4`, `refund_lines = []`, `recommended_refund_brl = 0.0`.
4. **No-action consistency:** Nếu `case_status == "no_action"` mà `recommended_refund_brl > 0`, hạ cấp sang `needs_investigation` (`confidence <= 0.5`).
5. **Action-required consistency:** Nếu `case_status == "action_required"` mà `resolution_actions` rỗng, hạ cấp sang `needs_investigation` (`confidence <= 0.5`).
6. **Confidence bounds:** Giới hạn `confidence` nằm trong `[0.0, 1.0]`, làm tròn 2 chữ số thập phân.

## 7. Reproducibility

- **Ngôn ngữ & môi trường:** Python 3.11+ trong `.venv` riêng, cài đặt qua `pip install -e ".[dev]"` từ `pyproject.toml`.
- **Cấu hình:** Quy tắc nghiệp vụ thuần (rule-based, `LLM_PROVIDER` để trống trong `.env`), không dùng seed ngẫu nhiên trong `solve_case`. Kết nối local MCP server tại `MCP_ENDPOINT=http://127.0.0.1:8001/mcp` với Bearer `MCP_API_KEY` bắt đầu bằng `sk-team-2A202603800_`.
- **Lệnh chạy tái lập:**
  - Server: `day24 mock-server` (hoặc `--fault-rate 0 | 0.05 | 0.2` khi thí nghiệm).
  - Chạy & kiểm tra: `day24 run --note "<note>"`, `day24 validate`, `day24 simulate`, `day24 package`, `day24 verify --mssv 2A202603800`.
