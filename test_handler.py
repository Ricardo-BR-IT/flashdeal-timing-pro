# test_handler.py
import datetime
import math
from typing import Dict, Any

import pytest

from handler import execute_action, handle_webhook

DEFAULT_PAYLOAD = {
    "deal_duration_hours": 6,
    "average_cart_value": 45.99,
    "historical_daily_visits": 12400,
    "discount_percent": 20,
    "previous_best_hour": 18,
    "budget_usd": 1500,
}


def _revenue_for_hour(hour: int, payload: Dict[str, Any]) -> float:
    """Replicate the revenue model from handler for test verification."""
    base_rate = 0.02
    discount_factor = 1 + payload["discount_percent"] / 100
    conversion_rate = base_rate * discount_factor
    hour_factor = 1 + 0.01 * ((hour - 12) % 24)
    conversions = payload["historical_daily_visits"] * conversion_rate
    revenue = conversions * payload["average_cart_value"] * hour_factor
    return round(revenue, 2)


def test_simulate_timing_default_payload():
    """Validate simulate_timing with the exact default payload."""
    result = execute_action("simulate_timing", DEFAULT_PAYLOAD, {})
    # Core keys
    assert result["action"] == "simulate_timing"
    assert isinstance(result["best_start_hour"], int)
    assert 0 <= result["best_start_hour"] < 24
    assert isinstance(result["expected_revenue"], float)
    assert isinstance(result["roi_percent"], float)

    # Re‑compute expected best hour/revenue
    hourly = {h: _revenue_for_hour(h, DEFAULT_PAYLOAD) for h in range(24)}
    best_hour, best_rev = max(hourly.items(), key=lambda kv: kv[1])
    assert result["best_start_hour"] == best_hour
    assert math.isclose(result["expected_revenue"], best_rev, rel_tol=1e-9)

    # ROI = (rev - budget) / budget * 100
    expected_roi = round((best_rev - DEFAULT_PAYLOAD["budget_usd"]) / DEFAULT_PAYLOAD["budget_usd"] * 100, 2)
    assert math.isclose(result["roi_percent"], expected_roi, rel_tol=1e-9)

    # Details dict mirrors payload values
    details = result["details"]
    for key in ("budget_usd", "average_cart_value", "historical_daily_visits", "discount_percent"):
        assert details[key] == DEFAULT_PAYLOAD[key]
    assert isinstance(details["hourly_revenues"], dict)
    assert details["hourly_revenues"] == hourly


def test_save_and_export_report_edge_cases():
    """Exercise save_scenario and export_report with realistic edge‑case payloads."""
    tenant_ctx: Dict[str, Any] = {}

    # Edge case payload: zero discount, high budget, low visits
    payload1 = {
        "deal_duration_hours": 12,
        "average_cart_value": 10.0,
        "historical_daily_visits": 100,
        "discount_percent": 0,
        "previous_best_hour": 5,
        "budget_usd": 0,  # zero budget to test ROI handling
    }

    # Save first scenario
    save_res = execute_action("save_scenario", payload1, tenant_ctx)
    assert save_res["action"] == "save_scenario"
    assert save_res["status"] == "saved"
    assert save_res["scenario_id"] == 1
    assert len(tenant_ctx["scenarios"]) == 1

    # Second scenario with large numbers
    payload2 = {
        "deal_duration_hours": 24,
        "average_cart_value": 999.99,
        "historical_daily_visits": 1_000_000,
        "discount_percent": 50,
        "previous_best_hour": 22,
        "budget_usd": 1_000_000,
    }
    save_res2 = execute_action("save_scenario", payload2, tenant_ctx)
    assert save_res2["scenario_id"] == 2
    assert len(tenant_ctx["scenarios"]) == 2

    # Export report
    report = execute_action("export_report", {}, tenant_ctx)
    assert report["action"] == "export_report"
    assert report["total_scenarios"] == 2

    # Manual revenue aggregation for verification
    rev1 = _revenue_for_hour(payload1["previous_best_hour"], payload1)
    rev2 = _revenue_for_hour(payload2["previous_best_hour"], payload2)
    total_rev = round(rev1 + rev2, 2)
    avg_rev = round(total_rev / 2, 2)

    assert math.isclose(report["total_revenue"], total_rev, rel_tol=1e-9)
    assert math.isclose(report["average_revenue"], avg_rev, rel_tol=1e-9)

    # Timestamp format sanity check
    generated_at = datetime.datetime.fromisoformat(report["generated_at"])
    assert generated_at.tzinfo is not None


def test_handle_webhook_simulate_and_unrecognized():
    """Validate webhook handling for a paid order and an unknown event."""
    tenant_ctx: Dict[str, Any] = {}

    # Paid order webhook should trigger simulate_timing
    event_type = "orders/12345/paid"
    webhook_res = handle_webhook(event_type, DEFAULT_PAYLOAD, tenant_ctx)
    assert webhook_res["handled"] is True
    assert webhook_res["event_type"] == event_type
    sim = webhook_res["simulation"]
    assert sim["action"] == "simulate_timing"
    assert "best_start_hour" in sim

    # Unrecognized event should be marked as not handled with reason
    unknown_res = handle_webhook("some/unknown/event", {}, tenant_ctx)
    assert unknown_res["handled"] is False
    assert unknown_res["reason"] == "unrecognized_event"


def test_invalid_payload_and_boundary_conditions():
    """Check resilience to missing keys, wrong types, and zero‑budget ROI."""
    tenant_ctx: Dict[str, Any] = {}

    # Missing required key
    incomplete = DEFAULT_PAYLOAD.copy()
    incomplete.pop("budget_usd")
    with pytest.raises(ValueError) as excinfo:
        execute_action("simulate_timing", incomplete, tenant_ctx)
    assert "Missing key: budget_usd" in str(excinfo.value)

    # Wrong type for a field
    bad_type = DEFAULT_PAYLOAD.copy()
    bad_type["historical_daily_visits"] = "many"
    with pytest.raises(ValueError) as excinfo2:
        execute_action("save_scenario", bad_type, tenant_ctx)
    assert "Invalid type for historical_daily_visits" in str(excinfo2.value)

    # Zero budget should yield ROI 0.0 (division guard)
    zero_budget_payload = DEFAULT_PAYLOAD.copy()
    zero_budget_payload["budget_usd"] = 0
    result = execute_action("simulate_timing", zero_budget_payload, {})
    assert result["roi_percent"] == 0.0