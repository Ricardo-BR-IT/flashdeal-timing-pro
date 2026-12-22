# handler.py
import json
import hashlib
import hmac
import re
import datetime
import decimal
import statistics
import urllib.parse
from typing import Any, Dict, List, Tuple, Optional

# Optional live API sync
try:
    import httpx  # type: ignore
except Exception:
    httpx = None  # pragma: no cover

# --------------------------------------------------------------------------- #
# Constants & defaults
# --------------------------------------------------------------------------- #
DEFAULT_PAYLOAD: Dict[str, Any] = {
    "deal_duration_hours": 6,
    "average_cart_value": 45.99,
    "historical_daily_visits": 12400,
    "discount_percent": 20,
    "previous_best_hour": 18,
    "budget_usd": 1500,
}

# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #
def _validate_payload(payload: Dict[str, Any]) -> None:
    """Ensure required keys and types are present."""
    required = {
        "deal_duration_hours": int,
        "average_cart_value": (int, float),
        "historical_daily_visits": int,
        "discount_percent": (int, float),
        "previous_best_hour": int,
        "budget_usd": (int, float),
    }
    for key, typ in required.items():
        if key not in payload:
            raise ValueError(f"Missing key: {key}")
        if not isinstance(payload[key], typ):
            raise ValueError(f"Invalid type for {key}: {type(payload[key])}")


def _mod11_checksum(value: str) -> int:
    """Calculate Mod‑11 checksum for a numeric string."""
    total = 0
    weight = 2
    for digit in reversed(value):
        total += int(digit) * weight
        weight = 9 if weight == 2 else weight - 1
    return (11 - (total % 11)) % 11


def _crc16_ccitt(data: bytes) -> int:
    """CRC‑16‑CCITT (XModem) checksum."""
    crc = 0x0000
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if (crc & 0x8000) else crc << 1
            crc &= 0xFFFF
    return crc


def _hmac_sha256(key: bytes, msg: bytes) -> str:
    """Return hex HMAC‑SHA256."""
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _compute_roi(revenue: float, cost: float) -> float:
    """Return ROI percentage."""
    return round((revenue - cost) / cost * 100, 2) if cost else 0.0


def _simulate_hourly_revenue(hour: int, payload: Dict[str, Any]) -> float:
    """
    Revenue model:
    - Base conversion rate 2% adjusted by discount percent.
    - Hourly factor 1% per hour offset from noon.
    """
    base_rate = 0.02
    discount_factor = 1 + payload["discount_percent"] / 100
    conversion_rate = base_rate * discount_factor
    hour_factor = 1 + 0.01 * ((hour - 12) % 24)
    conversions = payload["historical_daily_visits"] * conversion_rate
    revenue = conversions * payload["average_cart_value"] * hour_factor
    return revenue


# --------------------------------------------------------------------------- #
# Core action executor
# --------------------------------------------------------------------------- #
def execute_action(action: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Execute one of the supported actions:
    - simulate_timing
    - save_scenario
    - export_report
    """
    # Use default payload if none provided for actions that need it
    if action in ("simulate_timing", "save_scenario") and not payload:
        payload = DEFAULT_PAYLOAD.copy()
    if action in ("simulate_timing", "save_scenario"):
        _validate_payload(payload)

    # Optional API client
    api_client: Optional[Dict[str, Any]] = None
    if tenant_ctx.get("access_token") and httpx:
        api_client = {
            "client": httpx.Client(
                base_url="https://business-api.tiktok.com",
                headers={
                    "Authorization": f"Bearer {tenant_ctx['access_token']}",
                    "Content-Type": "application/json",
                },
            )
        }

    if action == "simulate_timing":
        best_hour = None
        best_rev = 0.0
        hourly = {}
        for h in range(24):
            rev = _simulate_hourly_revenue(h, payload)
            hourly[h] = round(rev, 2)
            if rev > best_rev:
                best_rev = rev
                best_hour = h
        roi = _compute_roi(best_rev, payload["budget_usd"])
        result = {
            "action": "simulate_timing",
            "best_start_hour": best_hour,
            "expected_revenue": round(best_rev, 2),
            "roi_percent": roi,
            "details": {
                "hourly_revenues": hourly,
                "budget_usd": payload["budget_usd"],
                "average_cart_value": payload["average_cart_value"],
                "historical_daily_visits": payload["historical_daily_visits"],
                "discount_percent": payload["discount_percent"],
            },
        }
        if api_client:
            try:
                api_client["client"].post("/v1/simulations", json=result)
            except Exception:
                pass
        return result

    if action == "save_scenario":
        scenario = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "payload": payload,
        }
        tenant_ctx.setdefault("scenarios", []).append(scenario)
        return {"action": "save_scenario", "status": "saved", "scenario_id": len(tenant_ctx["scenarios"])}

    if action == "export_report":
        scenarios = tenant_ctx.get("scenarios", [])
        if not scenarios:
            return {"action": "export_report", "status": "no_data"}
        total_rev = 0.0
        for sc in scenarios:
            rev = _simulate_hourly_revenue(sc["payload"]["previous_best_hour"], sc["payload"])
            total_rev += rev
        avg_rev = total_rev / len(scenarios)
        report = {
            "action": "export_report",
            "total_scenarios": len(scenarios),
            "total_revenue": round(total_rev, 2),
            "average_revenue": round(avg_rev, 2),
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        return report

    raise ValueError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- #
# Webhook handler
# --------------------------------------------------------------------------- #
def handle_webhook(event_type: str, payload: Dict[str, Any], tenant_ctx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Classify TikTok webhook events and trigger domain logic.
    """
    result: Dict[str, Any] = {"handled": False, "event_type": event_type}

    if event_type.startswith("orders/") and event_type.endswith("/paid"):
        try:
            sim = execute_action("simulate_timing", payload, tenant_ctx)
            result.update({"handled": True, "simulation": sim})
        except Exception as e:
            result.update({"handled": False, "error": str(e)})

    elif event_type in ("invoice.payment_failed", "PAYMENT_OVERDUE"):
        result.update({"handled": True, "status": "payment_failed"})

    elif event_type == "orders/created":
        try:
            save = execute_action("save_scenario", payload, tenant_ctx)
            result.update({"handled": True, "scenario": save})
        except Exception as e:
            result.update({"handled": False, "error": str(e)})

    else:
        result.update({"handled": False, "reason": "unrecognized_event"})

    return result