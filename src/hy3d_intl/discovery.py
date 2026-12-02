"""Read-only TokenHub model discovery. Platform catalog is not account activation."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

from .core import REGIONS

ACCESS_LIMIT = (
    "Online is platform status, not account entitlement. ACTIVE endpoints and funding "
    "are control-plane readiness only. No inference is called, and API-key scope, IP "
    "restrictions, account balance, and actual generation success remain unverified."
)
CATALOG_DOCUMENTATION = "https://www.tencentcloud.com/document/product/1300/78934"


def snapshot() -> dict[str, Any]:
    return json.loads(files("hy3d_intl").joinpath("model_catalog.json").read_text(encoding="utf-8"))


def _run(command: list[str]) -> dict[str, Any]:
    if shutil.which("thcli") is None:
        raise ValueError("Live discovery requires thcli on PATH with existing international login")
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(
            "Read-only thcli discovery failed; no automatic retry was attempted"
        ) from exc
    if result.returncode != 0:
        # CLI diagnostics can contain account data. Do not echo arbitrary stdout/stderr into MCP.
        raise ValueError(
            "Read-only thcli discovery failed. Check the selected international profile, "
            "credential expiry and CAM permissions using thcli; no login or activation was run."
        )
    try:
        payload = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("thcli discovery returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("thcli discovery returned a non-object response")
    return payload


def _pages(kind: str, region: str, profile: str | None, runner) -> list[dict[str, Any]]:
    if kind not in {"models", "endpoint"}:
        raise ValueError("Only read-only model and endpoint discovery is permitted")
    field = "ModelSet" if kind == "models" else "ModelEndpointSet"
    records: list[dict[str, Any]] = []
    expected = None
    for _ in range(200):
        command = ["thcli", kind, "list", "--site", "intl", "--region", region]
        if kind == "models":
            command.extend(["--type", "Vision"])
        command.extend(["--limit", "100", "--offset", str(len(records)), "--lang", "en", "--json"])
        if profile is not None:
            command.extend(["--profile", profile])
        payload = runner(command)
        if not isinstance(payload, dict):
            raise ValueError("Malformed model discovery response")
        rows, total = payload.get(field), payload.get("TotalCount")
        if not isinstance(rows, list) or type(total) is not int or total < 0:
            raise ValueError("Malformed discovery response: missing rows or TotalCount")
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError("Malformed discovery row")
        if expected is None:
            expected = total
        elif expected != total:
            raise ValueError("Catalog changed during pagination; repeat the read-only query")
        if len(records) + len(rows) > expected:
            raise ValueError("Invalid discovery pagination count")
        records.extend(rows)
        if len(records) == expected:
            return records
        if not rows:
            raise ValueError("Incomplete discovery pagination; not reporting partial access")
    raise ValueError("Discovery pagination exceeds the safe maximum of 200 pages")


def _regions(model: dict[str, Any]) -> list[str] | None:
    access = model.get("ModelAccessInfo")
    if not isinstance(access, dict) or not isinstance(access.get("ModelSiteRegions"), list):
        return None
    regions = set()
    for entry in access["ModelSiteRegions"]:
        if not isinstance(entry, dict):
            raise ValueError("Malformed model site/region metadata")
        if entry.get("Site") == "international":
            listed = entry.get("Regions")
            if not isinstance(listed, list) or not all(isinstance(r, str) for r in listed):
                raise ValueError("Malformed international region metadata")
            regions.update(listed)
    return sorted(regions)


def _free_remaining(endpoint: dict[str, Any]) -> float | None:
    detail = endpoint.get("ChargeDetail")
    try:
        if isinstance(detail, str):
            detail = json.loads(detail)
        quota = detail.get("FreeQuota") if isinstance(detail, dict) else None
        if not isinstance(quota, dict):
            return None
        expiry = quota.get("ExpireTime")
        if not isinstance(expiry, str):
            return None
        end = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        if end.tzinfo is None:
            return None
        if end <= datetime.now(UTC):
            return 0
        total, used = quota.get("TotalQuota"), quota.get("UsedQuota")
        if type(total) not in (int, float) or type(used) not in (int, float):
            return None
        if total < 0 or used < 0:
            return None
        return max(0, total - used)
    except (ValueError, TypeError, OverflowError):
        return None


def _access(model: dict[str, Any], endpoints: list[dict[str, Any]], region: str) -> dict[str, Any]:
    regions = _regions(model)
    matches = [e for e in endpoints if e.get("ModelId") == model.get("ModelId")]
    active = [e for e in matches if e.get("Status") == "ACTIVE"]
    postpaid = any(e.get("PaymentEnabled") is True for e in active)
    quota_values = [_free_remaining(e) for e in active]
    known_quota = [q for q in quota_values if q is not None]
    # Conservative maximum, not sum: endpoints may share a single model quota.
    remaining = max(known_quota) if known_quota else None
    if regions is None:
        readiness = "region_metadata_unknown"
    elif region not in regions:
        readiness = "region_not_supported"
    elif model.get("Status") != "online":
        readiness = "model_not_online"
    elif not active:
        readiness = "not_activated"
    elif postpaid:
        readiness = "active_postpaid"
    elif remaining is not None and remaining > 0:
        readiness = "active_quota_only"
    else:
        readiness = "active_no_confirmed_funding"
    return {
        "readiness": readiness,
        "active_endpoint_count": len(active),
        "postpaid_enabled": postpaid,
        "free_credits_remaining": remaining,
        "inference_verified": False,
    }


def list_models(
    *,
    live: bool = False,
    check_access: bool = False,
    region: str = "ap-singapore",
    profile: str | None = None,
    runner=None,
) -> dict[str, Any]:
    """Offline catalog or authenticated intl discovery, never inference/activation."""
    if type(live) is not bool or type(check_access) is not bool:
        raise ValueError("live and check_access must be booleans")
    if region not in REGIONS:
        raise ValueError(f"region must be one of {', '.join(REGIONS)}")
    if profile is not None and (not isinstance(profile, str) or not profile.strip()):
        raise ValueError("profile must be a non-empty existing thcli profile name")
    if check_access and not live:
        raise ValueError("check_access requires live discovery")
    cached = snapshot()
    if not live:
        rows = []
        for entry in cached["models"]:
            row = dict(entry)
            row["region_supported"] = region in row["international_regions"]
            row["account_access"] = None
            rows.append(row)
        return {
            "source": "packaged_snapshot",
            "last_verified": cached["last_verified"],
            "site": "international",
            "region": region,
            "live_api_called": False,
            "account_access_checked": False,
            "models": rows,
            "access_limit": ACCESS_LIMIT,
            "documentation": CATALOG_DOCUMENTATION,
        }
    runner = runner or _run
    all_models = _pages("models", region, profile, runner)
    endpoints = _pages("endpoint", region, profile, runner) if check_access else []
    known = {entry["model_id"]: entry for entry in cached["models"]}
    rows = []
    seen = set()
    for entry in all_models:
        model_id = entry.get("ModelId")
        if not isinstance(model_id, str) or not model_id.startswith("hy-3d-"):
            continue
        if model_id in seen:
            raise ValueError("Duplicate model ID in paginated catalog")
        seen.add(model_id)
        regions = _regions(entry)
        previous = known.get(model_id, {})
        reference = entry.get("ModelAPIInfo")
        reference = reference.get("Reference") if isinstance(reference, dict) else None
        rows.append(
            {
                "model_id": model_id,
                "name": entry.get("DisplayName", model_id),
                "category": previous.get("category", "unclassified_hy3d"),
                "platform_status": entry.get("Status", "unknown"),
                "international_regions": regions,
                "region_supported": region in regions if regions is not None else None,
                "api_reference": reference,
                "generation_adapter": "not_implemented",
                "account_access": _access(entry, endpoints, region) if check_access else None,
            }
        )
    return {
        "source": "live_tokenhub_control_plane",
        "queried_at": datetime.now(UTC).isoformat(),
        "site": "international",
        "region": region,
        "live_api_called": True,
        "account_access_checked": check_access,
        "models": rows,
        "access_limit": ACCESS_LIMIT,
        "documentation": CATALOG_DOCUMENTATION,
    }
