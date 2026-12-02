"""International-only API contract, validation and provenance. No implicit model selection."""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError

ENDPOINT = "hunyuan.intl.tencentcloudapi.com"
API_VERSION = "2023-09-01"
REGIONS = ("ap-singapore", "eu-frankfurt", "na-siliconvalley")
MODELS = ("3.0", "3.1")
SUBMIT_ACTION = "SubmitHunyuanTo3DProJob"
QUERY_ACTION = "QueryHunyuanTo3DProJob"
SUBMIT_DOC = "https://www.tencentcloud.com/document/product/1284/75540"
QUERY_DOC = "https://www.tencentcloud.com/document/product/1284/75541"
REGION_DOC = "https://www.tencentcloud.com/document/api/1284/75534"
MODEL_EVIDENCE_NOTE = (
    "The Model request selects the documented Global API version. The documented "
    "response does not report a model identifier or checkpoint. Request provenance "
    "is not independent proof of the provider's internal model."
)


@dataclass(frozen=True)
class Config:
    region: str = "ap-singapore"
    timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if self.region not in REGIONS:
            raise ValueError(f"region must be one of {', '.join(REGIONS)}")
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be an integer between 1 and 120")

    @classmethod
    def from_env(cls) -> Config:
        try:
            timeout = int(os.environ.get("HY3D_TIMEOUT_SECONDS", "30"))
        except ValueError as exc:
            raise ValueError("HY3D_TIMEOUT_SECONDS must be an integer") from exc
        return cls(os.environ.get("TENCENTCLOUD_REGION", "ap-singapore"), timeout)


def check_config(config: Config | None = None) -> dict[str, Any]:
    config = config or Config.from_env()
    return {
        "endpoint": ENDPOINT,
        "api_version": API_VERSION,
        "region": config.region,
        "credentials_present": bool(
            os.environ.get("TENCENTCLOUD_SECRET_ID") and os.environ.get("TENCENTCLOUD_SECRET_KEY")
        ),
        "session_token_present": bool(os.environ.get("TENCENTCLOUD_TOKEN")),
        "permission_verified": False,
        "live_api_called": False,
        "model_selection": "Explicit model argument required for every submission.",
    }


def capabilities() -> dict[str, Any]:
    from .discovery import list_models

    return {
        "generation_backend": "legacy_global_pro",
        "tokenhub_catalog": list_models(),
        "product": "Tencent HY 3D Global Pro",
        "endpoint": ENDPOINT,
        "api_version": API_VERSION,
        "request_regions": list(REGIONS),
        "models": [
            {
                "model": "3.0",
                "generation_types": ["Normal", "LowPoly", "Geometry", "Sketch"],
                "additional_views": ["left", "right", "back"],
            },
            {
                "model": "3.1",
                "generation_types": ["Normal", "Geometry"],
                "additional_views": [
                    "left",
                    "right",
                    "back",
                    "top",
                    "bottom",
                    "left_front",
                    "right_front",
                ],
            },
        ],
        "provider_default_if_model_omitted": "3.0",
        "model_evidence_limit": MODEL_EVIDENCE_NOTE,
        "submit_action": SUBMIT_ACTION,
        "query_action": QUERY_ACTION,
        "sources": [SUBMIT_DOC, QUERY_DOC, REGION_DOC],
        "scope": "Documented Global Pro generation and job query only; no China AI3D fallback.",
    }


def _url(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("image_url must be a non-empty HTTPS URL")
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("image_url must use HTTPS without embedded credentials")
        if parts.fragment or any(char.isspace() for char in value):
            raise ValueError("image_url must not contain fragments or whitespace")
        _ = parts.port
    except ValueError as exc:
        raise ValueError(
            "image_url must be a valid HTTPS URL without embedded credentials"
        ) from exc
    return value


def _encoded_image(value: str, *, additional: bool = False) -> str:
    if not isinstance(value, str) or len(value) > 8 * 1024 * 1024:
        raise ValueError("image base64 must be a string of at most 8 MiB")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid image base64") from exc
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
            allowed = {"JPEG", "PNG"} if additional else {"JPEG", "PNG", "WEBP"}
            if image.format not in allowed:
                raise ValueError(f"Unsupported image format; expected {', '.join(sorted(allowed))}")
            low, high = (129, 4999) if additional else (128, 5000)
            if not (low <= width <= high and low <= height <= high):
                raise ValueError(f"image resolution must be {low} to {high} pixels per side")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid image data") from exc
    return value


def _image_fields(
    image_url: str | None,
    image_path: str | None,
    image_base64: str | None,
    *,
    additional: bool = False,
) -> dict[str, str]:
    supplied = [value is not None for value in (image_url, image_path, image_base64)]
    if sum(supplied) > 1:
        raise ValueError("Specify only one image_url, image_path or image_base64")
    if image_url is not None:
        return {"ImageUrl": _url(image_url)}
    if image_path is not None:
        path = Path(image_path)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("image_path must be an existing absolute file path")
        if path.stat().st_size > 6 * 1024 * 1024:
            raise ValueError("local image must be at most 6 MiB before base64 encoding")
        image_base64 = base64.b64encode(path.read_bytes()).decode("ascii")
    if image_base64 is not None:
        return {"ImageBase64": _encoded_image(image_base64, additional=additional)}
    return {}


def build_request(
    *,
    model: str,
    prompt: str | None = None,
    image_url: str | None = None,
    image_path: str | None = None,
    image_base64: str | None = None,
    generate_type: str = "Normal",
    enable_pbr: bool = False,
    face_count: int | None = None,
    polygon_type: str | None = None,
    multi_view_images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    if model not in MODELS:
        raise ValueError("model must be explicitly selected as '3.0' or '3.1'")
    if generate_type not in {"Normal", "LowPoly", "Geometry", "Sketch"}:
        raise ValueError("generate_type must be Normal, LowPoly, Geometry or Sketch")
    if model == "3.1" and generate_type in {"LowPoly", "Sketch"}:
        raise ValueError(f"Model 3.1 does not support {generate_type}")
    if type(enable_pbr) is not bool:
        raise ValueError("enable_pbr must be a boolean")
    if generate_type == "Geometry" and enable_pbr:
        raise ValueError("PBR does not apply to Geometry; disable enable_pbr explicitly")
    body: dict[str, Any] = {"Model": model, "GenerateType": generate_type, "EnablePBR": enable_pbr}
    body.update(_image_fields(image_url, image_path, image_base64))
    has_image = bool(body.get("ImageUrl") or body.get("ImageBase64"))
    if prompt is not None:
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 1024:
            raise ValueError("prompt must contain 1 to 1024 characters, not just whitespace")
        body["Prompt"] = prompt
    if not has_image and prompt is None:
        raise ValueError("A prompt or image is required")
    if has_image and prompt is not None and generate_type != "Sketch":
        raise ValueError("prompt and image cannot coexist outside Sketch mode")
    if generate_type == "Sketch" and not has_image:
        raise ValueError("Sketch mode requires a sketch image")
    if face_count is not None:
        if type(face_count) is not int or not 3000 <= face_count <= 1500000:
            raise ValueError("face_count must be an integer between 3000 and 1500000")
        body["FaceCount"] = face_count
    if polygon_type is not None:
        if generate_type != "LowPoly" or polygon_type not in {"triangle", "quadrilateral"}:
            raise ValueError("polygon_type applies only to LowPoly: triangle or quadrilateral")
        body["PolygonType"] = polygon_type
    if multi_view_images is not None:
        if not has_image or generate_type == "Sketch":
            raise ValueError("multi_view_images requires a main image, not Sketch mode")
        max_views = 3 if model == "3.0" else 7
        if not isinstance(multi_view_images, list) or not 1 <= len(multi_view_images) <= max_views:
            raise ValueError(f"multi_view_images must contain 1 to {max_views} views")
        angles = {"left", "right", "back"}
        if model == "3.1":
            angles.update({"top", "bottom", "left_front", "right_front"})
        seen: set[str] = set()
        views = []
        encoded_size = 0
        for view in multi_view_images:
            if not isinstance(view, dict) or set(view) - {
                "view",
                "image_url",
                "image_path",
                "image_base64",
            }:
                raise ValueError("Each additional view must specify view and one image source")
            angle = view.get("view")
            if angle not in angles:
                raise ValueError(f"Unsupported view angle for model {model}")
            if angle in seen:
                raise ValueError("Additional view angles must be unique")
            seen.add(angle)
            fields = _image_fields(
                view.get("image_url"),
                view.get("image_path"),
                view.get("image_base64"),
                additional=True,
            )
            if not fields:
                raise ValueError("Each additional view requires an image")
            encoded_size += len(fields.get("ImageBase64", ""))
            if encoded_size > 8 * 1024 * 1024:
                raise ValueError("Combined additional-view base64 exceeds 8 MiB")
            item = {"ViewType": angle}
            item.update({"View" + key: value for key, value in fields.items()})
            views.append(item)
        body["MultiViewImages"] = views
    return body


def _revalidate(body: dict[str, Any]) -> dict[str, Any]:
    keys = {
        "Model",
        "Prompt",
        "ImageUrl",
        "ImageBase64",
        "GenerateType",
        "EnablePBR",
        "FaceCount",
        "PolygonType",
        "MultiViewImages",
    }
    if not isinstance(body, dict) or set(body) - keys:
        raise ValueError("Unknown submission request fields")
    additional = body.get("MultiViewImages")
    views = None
    if additional is not None:
        if not isinstance(additional, list):
            raise ValueError("MultiViewImages must be an array")
        views = []
        for view in additional:
            if not isinstance(view, dict) or set(view) - {
                "ViewType",
                "ViewImageUrl",
                "ViewImageBase64",
            }:
                raise ValueError("Unknown additional view fields")
            views.append(
                {
                    "view": view.get("ViewType"),
                    **({"image_url": view["ViewImageUrl"]} if "ViewImageUrl" in view else {}),
                    **(
                        {"image_base64": view["ViewImageBase64"]}
                        if "ViewImageBase64" in view
                        else {}
                    ),
                }
            )
    return build_request(
        model=body.get("Model"),
        prompt=body.get("Prompt"),
        image_url=body.get("ImageUrl"),
        image_base64=body.get("ImageBase64"),
        generate_type=body.get("GenerateType", "Normal"),
        enable_pbr=body.get("EnablePBR", False),
        face_count=body.get("FaceCount"),
        polygon_type=body.get("PolygonType"),
        multi_view_images=views,
    )


def preview(body: dict[str, Any], config: Config | None = None) -> dict[str, Any]:
    config = config or Config.from_env()
    body = _revalidate(body)
    return {
        "live_api_called": False,
        "request": body,
        "request_evidence": _evidence(SUBMIT_ACTION, body, {}, config),
    }


def _evidence(
    action: str, body: dict[str, Any], response: dict[str, Any], config: Config
) -> dict[str, Any]:
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {
        "endpoint": ENDPOINT,
        "api_version": API_VERSION,
        "region": config.region,
        "action": action,
        "requested_model": body.get("Model"),
        "provider_reported_model": response.get("Model"),
        "request_id": response.get("RequestId"),
        "job_id": response.get("JobId", body.get("JobId")),
        "payload_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "payload_hash_basis": "Canonical JSON request object, not raw HTTP bytes.",
        "model_evidence_limit": MODEL_EVIDENCE_NOTE,
    }


def make_sdk_client(config: Config):
    from tencentcloud.common.credential import Credential
    from tencentcloud.common.profile.client_profile import ClientProfile
    from tencentcloud.common.profile.http_profile import HttpProfile
    from tencentcloud.common.retry import NoopRetryer
    from tencentcloud.hunyuan.v20230901.hunyuan_client import HunyuanClient

    secret_id = os.environ.get("TENCENTCLOUD_SECRET_ID")
    secret_key = os.environ.get("TENCENTCLOUD_SECRET_KEY")
    if not secret_id or not secret_key:
        raise ValueError("Tencent Cloud credentials are required for live calls")
    # Never permit an installed China SDK to silently redirect these calls.
    if (HunyuanClient._endpoint, HunyuanClient._apiVersion, HunyuanClient._service) != (
        ENDPOINT,
        API_VERSION,
        "hunyuan",
    ):
        raise ValueError("Incorrect SDK installation; install the isolated international SDK")
    logging.getLogger("tencentcloud_sdk_common").setLevel(logging.WARNING)
    profile = ClientProfile(
        httpProfile=HttpProfile(endpoint=ENDPOINT, reqTimeout=config.timeout_seconds),
        language="en-US",
        disable_region_breaker=True,
        retryer=NoopRetryer(),
    )
    return HunyuanClient(
        Credential(secret_id, secret_key, os.environ.get("TENCENTCLOUD_TOKEN")),
        config.region,
        profile,
    )


class APIError(RuntimeError):
    """A single failed API attempt. No automatic retry or fallback occurs."""

    def __init__(self, code: str, message: str, request_id: str | None = None):
        self.code = code
        self.message = message
        self.request_id = request_id
        super().__init__(
            f"{code}: {message}" + (f" [RequestId: {request_id}]" if request_id else "")
        )


class GlobalClient:
    def __init__(self, config: Config | None = None, *, sdk_client=None):
        self.config = config or Config.from_env()
        self._sdk = sdk_client

    def _call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        if self._sdk is None:
            self._sdk = make_sdk_client(self.config)
        try:
            raw = self._sdk.call(action, body)
            parsed = json.loads(raw)
            response = parsed["Response"]
            if not isinstance(response, dict):
                raise ValueError("Provider response is not an object")
        except Exception as exc:
            message = str(exc)
            for key in ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY", "TENCENTCLOUD_TOKEN"):
                value = os.environ.get(key)
                if value:
                    message = message.replace(value, "[redacted]")
            raise APIError(
                getattr(exc, "code", type(exc).__name__), message, getattr(exc, "requestId", None)
            ) from exc
        if "Error" in response:
            error = response["Error"]
            raise APIError(
                error.get("Code", "APIError"),
                error.get("Message", "Provider error"),
                response.get("RequestId"),
            )
        return {
            "provider_response": response,
            "request_evidence": _evidence(action, body, response, self.config),
        }

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        body = _revalidate(body)
        result = self._call(SUBMIT_ACTION, body)
        job_id = result["provider_response"].get("JobId")
        if not isinstance(job_id, str) or not job_id:
            raise APIError(
                "InvalidResponse",
                "Submission did not return a JobId; do not resubmit automatically",
                result["provider_response"].get("RequestId"),
            )
        result["query_arguments"] = {"job_id": job_id}
        return result

    def query(self, job_id: str) -> dict[str, Any]:
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 256:
            raise ValueError("job_id must be a non-empty string of at most 256 characters")
        return self._call(QUERY_ACTION, {"JobId": job_id})

    def wait(
        self, job_id: str, *, max_queries: int = 3, interval_seconds: float = 10
    ) -> dict[str, Any]:
        validate_wait_options(max_queries, interval_seconds)
        for index in range(max_queries):
            result = self.query(job_id)
            status = result["provider_response"].get("Status")
            if status not in {"WAIT", "RUN", "DONE", "FAIL"}:
                raise APIError(
                    "UnknownStatus",
                    "Provider returned an undocumented job status",
                    result["provider_response"].get("RequestId"),
                )
            result["queries_performed"] = index + 1
            result["polling_exhausted"] = False
            if status in {"DONE", "FAIL"}:
                return result
            if index + 1 < max_queries:
                time.sleep(interval_seconds)
        result["polling_exhausted"] = True
        return result


def validate_wait_options(max_queries: int, interval_seconds: float) -> None:
    if type(max_queries) is not int or not 1 <= max_queries <= 60:
        raise ValueError("max_queries must be an integer between 1 and 60")
    if (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, (int, float))
        or not 0 <= interval_seconds <= 60
    ):
        raise ValueError("interval_seconds must be between 0 and 60")
