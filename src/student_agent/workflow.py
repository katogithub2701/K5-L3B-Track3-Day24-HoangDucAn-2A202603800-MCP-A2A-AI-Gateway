from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _round_brl(value: float) -> float:
    return round(float(value), 2)


def _unique_strs(values: list[str], limit: int = 20) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))[:limit]


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _calendar_day(value: str | None) -> str | None:
    if not value:
        return None
    return str(value).strip()[:10]


class _TraceHelper:
    """Emit observable multi-agent trace events and track consumed evidence_refs."""

    def __init__(self, trace: TraceWriter, case_id: str) -> None:
        self._trace = trace
        self._case_id = case_id
        self.consumed_refs: list[str] = []

    def assign(self, target: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consumed(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> str:
        ref = evidence["evidence_ref"]
        if ref not in self.consumed_refs:
            self.consumed_refs.append(ref)
        self._trace.emit(
            case_id=self._case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return ref

    def handoff(self, actor: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, evidence_refs: list[str]) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=_unique_strs(evidence_refs, 20),
        )

    def verified(self, decision_code: str, evidence_refs: list[str]) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=decision_code,
            evidence_refs=_unique_strs(evidence_refs, 20),
        )


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str],
    item_ids: list[str],
    seller_ids: list[str],
    payment_references: list[str],
    shipment_ids: list[str],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    total_refund = _round_brl(sum(line["amount_brl"] for line in refund_lines))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
        },
        "affected_entities": {
            "order_ids": _unique_strs(order_ids),
            "item_ids": _unique_strs(item_ids),
            "seller_ids": _unique_strs(seller_ids),
            "payment_references": _unique_strs(payment_references),
            "shipment_ids": _unique_strs(shipment_ids),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _unique_strs(evidence_refs, limit=30),
        "data_conflicts": data_conflicts[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": total_refund,
            "refund_lines": refund_lines[:10],
        },
        "resolution_actions": _unique_strs(resolution_actions, limit=8),
    }


def _verify_and_finalize(
    output: dict[str, Any], tracer: _TraceHelper
) -> dict[str, Any]:
    """Verifier checks all invariants before finalizing."""
    consumed_set = set(tracer.consumed_refs)
    output["evidence_refs"] = _unique_strs(
        [r for r in output["evidence_refs"] if r in consumed_set], limit=30
    )

    lines = output["financial_resolution"]["refund_lines"]
    expected_total = _round_brl(sum(line["amount_brl"] for line in lines))
    output["financial_resolution"]["recommended_refund_brl"] = expected_total

    assessment = output["assessment"]
    assessment["confidence"] = round(max(0.0, min(1.0, assessment["confidence"])), 2)

    if not output["evidence_refs"]:
        assessment["primary_issue"] = "insufficient_evidence"
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = 0.2
        output["financial_resolution"]["refund_lines"] = []
        output["financial_resolution"]["recommended_refund_brl"] = 0.0
        tracer.verified("DOWNGRADED_NO_EVIDENCE", [])
        return output

    if assessment["primary_issue"] == "insufficient_evidence":
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], 0.4)
        output["financial_resolution"]["refund_lines"] = []
        output["financial_resolution"]["recommended_refund_brl"] = 0.0
        tracer.verified("PASS_INSUFFICIENT_EVIDENCE", output["evidence_refs"])
        return output

    if assessment["case_status"] == "no_action" and expected_total > 0:
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], 0.5)
        tracer.verified("DOWNGRADED_NO_ACTION_WITH_REFUND", output["evidence_refs"])
        return output

    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], 0.5)
        tracer.verified("DOWNGRADED_MISSING_ACTIONS", output["evidence_refs"])
        return output

    tracer.verified("PASS", output["evidence_refs"])
    return output


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent workflow: Coordinator -> Order -> Payment/Refund/Shipment -> Policy -> Verifier."""
    cid = case["case_id"]
    tracer = _TraceHelper(trace, cid)
    order_ids_in_case = case.get("referenced_order_ids") or []
    order_id = order_ids_in_case[0] if order_ids_in_case else None

    if not order_id:
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="MISSING_ORDER_ID",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(out, tracer)

    # 1. Order / Item Agent
    tracer.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    order_ref = tracer.consumed("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]

    if not order_data.get("found", True):
        tracer.handoff("order-agent", "ORDER_NOT_FOUND")
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.3,
            order_ids=[order_id],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[order_ref],
            data_conflicts=[],
            refund_lines=[],
            resolution_actions=["REQUEST_CUSTOMER_ORDER_DETAILS"],
        )
        return _verify_and_finalize(out, tracer)

    items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
    items_ref = tracer.consumed("order-agent", "get_order_items", items_ev)
    items_list = items_ev["data"].get("items") or []
    item_ids = [
        str(it.get("item_id") or it.get("order_item_id") or it.get("product_id"))
        for it in items_list
        if it.get("item_id") or it.get("order_item_id") or it.get("product_id")
    ]
    seller_ids = _unique_strs([str(it["seller_id"]) for it in items_list if it.get("seller_id")])
    items_total = _round_brl(
        sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items_list)
    )
    freight_total = _round_brl(sum(float(it.get("freight_value", 0.0)) for it in items_list))
    tracer.handoff("order-agent", "ORDER_FOUND")

    # 2. Payment Agent
    tracer.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
    pay_ref = tracer.consumed("payment-agent", "get_payments", pay_ev)
    payments = pay_ev["data"].get("payments") or []
    captured = [p for p in payments if p.get("status") == "captured"]
    pay_refs_ids = [str(p["payment_reference"]) for p in payments if p.get("payment_reference")]
    total_captured = _round_brl(sum(float(p.get("payment_value", 0.0)) for p in captured))
    tracer.handoff("payment-agent", "PAYMENTS_CHECKED")

    used_refs = [order_ref, items_ref, pay_ref]
    order_status = str(order_data.get("order_status", ""))

    # 3. Refund Agent (for canceled/unavailable orders or refund-related complaints)
    msg_lower = str(case.get("customer_message", "")).lower()
    if order_status in ("canceled", "unavailable") or "refund" in msg_lower:
        tracer.assign("refund-agent", "CHECK_REFUNDS")
        ref_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
        ref_ev_id = tracer.consumed("refund-agent", "get_refunds", ref_ev)
        used_refs.append(ref_ev_id)
        refunds = ref_ev["data"].get("refunds") or []
        tracer.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUNDS")

        failed_refunds = [r for r in refunds if r.get("status") == "failed"]
        pending_refunds = [r for r in refunds if r.get("status") == "pending"]

        if failed_refunds:
            tracer.assign("policy-agent", "CHECK_REFUND_SLA_POLICY")
            pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund_sla")
            pol_ref = tracer.consumed("policy-agent", "get_policy", pol_ev)
            used_refs.append(pol_ref)
            tracer.policy_decided("REISSUE_FAILED_REFUND", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")

            refund_lines = [
                {
                    "reason_code": "FAILED_REFUND_REISSUE",
                    "amount_brl": _round_brl(float(r.get("amount", 0.0))),
                    "entity_id": str(r.get("refund_id") or order_id),
                }
                for r in failed_refunds
            ]
            out = _build_output(
                case_id=cid,
                primary_issue="refund_failed",
                case_status="action_required",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=refund_lines,
                resolution_actions=["REISSUE_FAILED_REFUND"],
            )
            return _verify_and_finalize(out, tracer)

        if pending_refunds:
            tracer.assign("policy-agent", "CHECK_REFUND_SLA_POLICY")
            pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund_sla")
            pol_ref = tracer.consumed("policy-agent", "get_policy", pol_ev)
            used_refs.append(pol_ref)
            tracer.policy_decided("REFUND_PENDING_WITHIN_SLA", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")

            out = _build_output(
                case_id=cid,
                primary_issue="refund_pending",
                case_status="no_action",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code="REFUND_PROCESSING_WITHIN_SLA",
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=[],
                resolution_actions=["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"],
            )
            return _verify_and_finalize(out, tracer)

        if order_status in ("canceled", "unavailable") and total_captured > 0:
            tracer.assign("policy-agent", "CHECK_REFUND_POLICY")
            pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund")
            pol_ref = tracer.consumed("policy-agent", "get_policy", pol_ev)
            used_refs.append(pol_ref)
            tracer.policy_decided("REFUND_FULL_CAPTURED", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")

            issue = "canceled_order_paid" if order_status == "canceled" else "unavailable_order_paid"
            cause = "CANCELED_ORDER_CHARGED" if order_status == "canceled" else "UNAVAILABLE_ORDER_CHARGED"
            party_type = "platform" if order_status == "canceled" else "seller"
            party_id = seller_ids[0] if (party_type == "seller" and seller_ids) else None

            out = _build_output(
                case_id=cid,
                primary_issue=issue,
                case_status="action_required",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code=cause,
                responsible_parties=[{"party_type": party_type, "party_id": party_id}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=[
                    {"reason_code": cause, "amount_brl": total_captured, "entity_id": order_id}
                ],
                resolution_actions=["ISSUE_FULL_REFUND"],
            )
            return _verify_and_finalize(out, tracer)

    # 4. Payment anomalies (duplicate_charge / payment_mismatch / valid_split_payment)
    if len(captured) > 1 or (items_list and total_captured - items_total > 0.01):
        tracer.assign("policy-agent", "CHECK_PAYMENT_POLICY")
        pol_ev = await gateway.call("get_policy", case_id=cid, topic="payments")
        pol_ref = tracer.consumed("policy-agent", "get_policy", pol_ev)
        used_refs.append(pol_ref)

        auth_counts = Counter(
            (p.get("authorization_id"), _round_brl(float(p.get("payment_value", 0.0))))
            for p in captured
            if p.get("authorization_id")
        )
        dup_keys = {k for k, cnt in auth_counts.items() if cnt > 1}

        if dup_keys:
            tracer.policy_decided("DUPLICATE_CAPTURE_REFUND", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")
            seen: set[tuple[Any, float]] = set()
            refund_lines = []
            for p in captured:
                key = (p.get("authorization_id"), _round_brl(float(p.get("payment_value", 0.0))))
                if key in dup_keys:
                    if key in seen:
                        refund_lines.append(
                            {
                                "reason_code": "DUPLICATE_CAPTURE",
                                "amount_brl": key[1],
                                "entity_id": str(p.get("payment_reference") or order_id),
                            }
                        )
                    else:
                        seen.add(key)
            out = _build_output(
                case_id=cid,
                primary_issue="duplicate_charge",
                case_status="action_required",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code="DUPLICATE_PAYMENT_CAPTURE",
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=refund_lines,
                resolution_actions=["REFUND_DUPLICATE_CAPTURE"],
            )
            return _verify_and_finalize(out, tracer)

        if items_list and total_captured - items_total > 0.01:
            overcharge = _round_brl(total_captured - items_total)
            tracer.policy_decided("PAYMENT_OVERCHARGE_REFUND", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")
            out = _build_output(
                case_id=cid,
                primary_issue="payment_mismatch",
                case_status="action_required",
                confidence=0.92,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code="PAYMENT_AMOUNT_MISMATCH",
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=[
                    {
                        "reason_code": "OVERCHARGE_DIFFERENCE",
                        "amount_brl": overcharge,
                        "entity_id": order_id,
                    }
                ],
                resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE"],
            )
            return _verify_and_finalize(out, tracer)

        if len(captured) > 1 and items_list and abs(total_captured - items_total) <= 0.01:
            tracer.policy_decided("VALID_SPLIT_PAYMENT_NO_ACTION", [pol_ref])
            tracer.handoff("policy-agent", "POLICY_APPLIED")
            out = _build_output(
                case_id=cid,
                primary_issue="valid_split_payment",
                case_status="no_action",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs_ids,
                shipment_ids=[],
                cause_code="VALID_SPLIT_PAYMENT",
                responsible_parties=[{"party_type": "customer", "party_id": order_data.get("customer_id")}],
                evidence_refs=used_refs,
                data_conflicts=[],
                refund_lines=[],
                resolution_actions=["EXPLAIN_SPLIT_PAYMENT"],
            )
            return _verify_and_finalize(out, tracer)

    # 5. Shipment Agent & Data Conflicts
    tracer.assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
    ship_ref = tracer.consumed("shipment-agent", "get_shipment", ship_ev)
    used_refs.append(ship_ref)
    ship_data = ship_ev["data"]

    if not ship_data.get("found", True):
        tracer.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.3,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs_ids,
            shipment_ids=[],
            cause_code="SHIPMENT_EVIDENCE_MISSING",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=used_refs,
            data_conflicts=[],
            refund_lines=[],
            resolution_actions=["REQUEST_CARRIER_INVESTIGATION"],
        )
        return _verify_and_finalize(out, tracer)

    shipment_id = str(ship_data.get("shipment_id") or "")
    shipment_ids = [shipment_id] if shipment_id else []
    tracer.handoff("shipment-agent", "SHIPMENT_FOUND")

    data_conflicts: list[dict[str, Any]] = []
    order_deliv = order_data.get("order_delivered_customer_date")
    ship_deliv = ship_data.get("delivered_at")
    if order_deliv and ship_deliv and str(order_deliv).strip() != str(ship_deliv).strip():
        tracer.assign("policy-agent", "RESOLVE_DATA_CONFLICT")
        ds_ev = await gateway.call("get_policy", case_id=cid, topic="data_sources")
        ds_ref = tracer.consumed("policy-agent", "get_policy", ds_ev)
        used_refs.append(ds_ref)
        tracer.policy_decided("CARRIER_TRACKING_AUTHORITATIVE", [ds_ref])
        tracer.handoff("policy-agent", "CONFLICT_RESOLVED")
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order.order_delivered_customer_date", "shipment.delivered_at"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )

    auth_delivered_at = ship_deliv or order_deliv
    auth_estimated_at = ship_data.get("estimated_delivery_date") or order_data.get(
        "order_estimated_delivery_date"
    )
    delivered_day = _calendar_day(auth_delivered_at)
    estimated_day = _calendar_day(auth_estimated_at)

    if not delivered_day or not estimated_day:
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.3,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs_ids,
            shipment_ids=shipment_ids,
            cause_code="MISSING_DELIVERY_DATES",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=used_refs,
            data_conflicts=data_conflicts,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(out, tracer)

    tracer.assign("policy-agent", "CHECK_LATE_DELIVERY_POLICY")
    late_pol_ev = await gateway.call("get_policy", case_id=cid, topic="late_delivery")
    late_pol_ref = tracer.consumed("policy-agent", "get_policy", late_pol_ev)
    used_refs.append(late_pol_ref)

    if delivered_day > estimated_day:
        handed_ts = _parse_ts(ship_data.get("handed_to_carrier_at") or order_data.get("order_delivered_carrier_date"))
        limit_timestamps = [_parse_ts(it.get("shipping_limit_date")) for it in items_list]
        valid_limits = [ts for ts in limit_timestamps if ts is not None]
        latest_limit = max(valid_limits) if valid_limits else _parse_ts(ship_data.get("shipping_limit_date"))

        if handed_ts and latest_limit and handed_ts > latest_limit:
            issue = "late_delivery_seller"
            cause = "SELLER_LATE_HANDOFF"
            responsible = [{"party_type": "seller", "party_id": seller_ids[0] if seller_ids else None}]
        else:
            issue = "late_delivery_logistics"
            cause = "CARRIER_TRANSIT_DELAY"
            responsible = [
                {
                    "party_type": "logistics_provider",
                    "party_id": ship_data.get("carrier_id"),
                }
            ]

        tracer.policy_decided(f"LATE_DELIVERY_{issue.upper()}", [late_pol_ref])
        tracer.handoff("policy-agent", "POLICY_APPLIED")

        refund_lines = (
            [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight_total, "entity_id": order_id}]
            if freight_total > 0
            else []
        )
        out = _build_output(
            case_id=cid,
            primary_issue=issue,
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs_ids,
            shipment_ids=shipment_ids,
            cause_code=cause,
            responsible_parties=responsible,
            evidence_refs=used_refs,
            data_conflicts=data_conflicts,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_FREIGHT_FOR_LATE_DELIVERY"],
        )
        return _verify_and_finalize(out, tracer)

    # Delivered on or before estimated date -> customer claim unsupported
    tracer.policy_decided("DELIVERY_ON_TIME_UNSUPPORTED_CLAIM", [late_pol_ref])
    tracer.handoff("policy-agent", "POLICY_APPLIED")
    out = _build_output(
        case_id=cid,
        primary_issue="unsupported_claim",
        case_status="no_action",
        confidence=0.95,
        order_ids=[order_id],
        item_ids=item_ids,
        seller_ids=seller_ids,
        payment_references=pay_refs_ids,
        shipment_ids=shipment_ids,
        cause_code="CLAIM_CONTRADICTED_BY_EVIDENCE",
        responsible_parties=[{"party_type": "customer", "party_id": order_data.get("customer_id")}],
        evidence_refs=used_refs,
        data_conflicts=data_conflicts,
        refund_lines=[],
        resolution_actions=["CLOSE_UNSUPPORTED_CLAIM"],
    )
    return _verify_and_finalize(out, tracer)
