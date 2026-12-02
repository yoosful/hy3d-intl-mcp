import importlib
import importlib.util
import json
from unittest.mock import Mock

import pytest


def core():
    assert importlib.util.find_spec("hy3d_intl") is not None, "HY3D package is not implemented"
    return importlib.import_module("hy3d_intl.core")


@pytest.mark.parametrize("model", ["3.0", "3.1"])
def test_model_is_sent_explicitly(model):
    c = core()
    assert c.build_request(model=model, prompt="A chair")["Model"] == model


@pytest.mark.parametrize("model", [None, "", "latest", "2.1", 3.1])
def test_unknown_or_missing_model_is_rejected(model):
    with pytest.raises(ValueError, match="model"):
        core().build_request(model=model, prompt="A chair")


@pytest.mark.parametrize("generate_type", ["LowPoly", "Sketch"])
def test_31_unsupported_modes_rejected(generate_type):
    with pytest.raises(ValueError, match="3.1"):
        core().build_request(model="3.1", prompt="A chair", generate_type=generate_type)


def test_30_sketch_accepts_image_with_prompt():
    req = core().build_request(
        model="3.0", prompt="chair", image_url="https://example.com/a.png", generate_type="Sketch"
    )
    assert req["GenerateType"] == "Sketch"


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"prompt": "   "},
        {"prompt": "x" * 1025},
        {"prompt": "a", "image_url": "https://example.com/a.png"},
        {"image_url": "file:///tmp/a.png"},
        {"image_url": "https://user:secret@example.com/a.png"},
    ],
)
def test_invalid_inputs_rejected(kwargs):
    with pytest.raises(ValueError):
        core().build_request(model="3.0", **kwargs)


@pytest.mark.parametrize("count", [2999, 1500001, True])
def test_face_count_limits(count):
    with pytest.raises(ValueError):
        core().build_request(model="3.1", prompt="chair", face_count=count)


def test_geometry_does_not_silently_accept_pbr():
    with pytest.raises(ValueError, match="PBR"):
        core().build_request(model="3.1", prompt="chair", generate_type="Geometry", enable_pbr=True)


def test_30_top_view_rejected():
    with pytest.raises(ValueError, match="3.0"):
        core().build_request(
            model="3.0",
            image_url="https://example.com/a.png",
            multi_view_images=[{"view": "top", "image_url": "https://example.com/b.png"}],
        )


def test_31_top_view_serializes_correctly():
    req = core().build_request(
        model="3.1",
        image_url="https://example.com/a.png",
        multi_view_images=[{"view": "top", "image_url": "https://example.com/b.png"}],
    )
    assert req["MultiViewImages"] == [
        {"ViewType": "top", "ViewImageUrl": "https://example.com/b.png"}
    ]


def test_multiview_requires_image_and_unique_angles():
    for kwargs in [
        {
            "prompt": "chair",
            "multi_view_images": [{"view": "left", "image_url": "https://example.com/a.png"}],
        },
        {
            "image_url": "https://example.com/a.png",
            "multi_view_images": [{"view": "left", "image_url": "https://example.com/b.png"}] * 2,
        },
    ]:
        with pytest.raises(ValueError):
            core().build_request(model="3.1", **kwargs)


def test_only_documented_international_regions():
    c = core()
    for region in ["ap-singapore", "eu-frankfurt", "na-siliconvalley"]:
        assert c.Config(region=region).region == region
    with pytest.raises(ValueError):
        c.Config(region="ap-guangzhou")


def test_sdk_receives_exact_model_and_international_metadata():
    c = core()
    sdk = Mock()
    sdk.call.return_value = json.dumps(
        {"Response": {"JobId": "job-1", "RequestId": "request-1", "FutureField": 7}}
    )
    result = c.GlobalClient(c.Config(), sdk_client=sdk).submit(
        c.build_request(model="3.1", prompt="chair")
    )
    action, body = sdk.call.call_args.args
    assert action == "SubmitHunyuanTo3DProJob"
    assert body["Model"] == "3.1"
    assert result["provider_response"]["FutureField"] == 7
    evidence = result["request_evidence"]
    assert evidence["endpoint"] == "hunyuan.intl.tencentcloudapi.com"
    assert evidence["api_version"] == "2023-09-01"
    assert evidence["requested_model"] == "3.1"
    assert evidence["provider_reported_model"] is None
    assert evidence["request_id"] == "request-1"
    assert len(evidence["payload_sha256"]) == 64
    assert "chair" not in json.dumps(evidence)


def test_submission_does_not_retry():
    c = core()
    sdk = Mock()
    sdk.call.side_effect = TimeoutError("timeout")
    with pytest.raises(c.APIError):
        c.GlobalClient(c.Config(), sdk_client=sdk).submit(
            c.build_request(model="3.1", prompt="chair")
        )
    assert sdk.call.call_count == 1


def test_sdk_api_error_is_not_success():
    c = core()
    sdk = Mock()
    sdk.call.return_value = json.dumps(
        {"Response": {"Error": {"Code": "AuthFailure", "Message": "denied"}, "RequestId": "r1"}}
    )
    with pytest.raises(c.APIError, match="AuthFailure"):
        c.GlobalClient(c.Config(), sdk_client=sdk).submit(
            c.build_request(model="3.1", prompt="chair")
        )


def test_query_does_not_invent_model_evidence():
    c = core()
    sdk = Mock()
    sdk.call.return_value = json.dumps(
        {"Response": {"Status": "DONE", "ResultFile3Ds": [], "RequestId": "r2"}}
    )
    result = c.GlobalClient(c.Config(), sdk_client=sdk).query("job-1")
    assert sdk.call.call_args.args == ("QueryHunyuanTo3DProJob", {"JobId": "job-1"})
    assert result["request_evidence"]["requested_model"] is None
    assert result["request_evidence"]["provider_reported_model"] is None


def test_config_check_does_not_leak_credentials(monkeypatch):
    c = core()
    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "secret-marker-id")
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "secret-marker-key")
    output = json.dumps(c.check_config())
    assert "secret-marker" not in output
    assert "permission_verified" in output


def test_missing_credentials_only_blocks_live_client(monkeypatch):
    c = core()
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    assert c.build_request(model="3.1", prompt="chair")["Model"] == "3.1"
    with pytest.raises(ValueError, match="credentials"):
        c.make_sdk_client(c.Config())


def test_wait_only_queries_original_job():
    c = core()
    sdk = Mock()
    sdk.call.side_effect = [
        json.dumps({"Response": {"Status": status, "RequestId": "r"}})
        for status in ["WAIT", "RUN", "DONE"]
    ]
    result = c.GlobalClient(c.Config(), sdk_client=sdk).wait(
        "job-1", max_queries=3, interval_seconds=0
    )
    assert result["provider_response"]["Status"] == "DONE"
    assert all(
        call.args == ("QueryHunyuanTo3DProJob", {"JobId": "job-1"})
        for call in sdk.call.call_args_list
    )


def test_actual_sdk_configuration_is_international(monkeypatch):
    c = core()
    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "mock-id")
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "mock-key")
    client = c.make_sdk_client(c.Config())
    assert client._endpoint == "hunyuan.intl.tencentcloudapi.com"
    assert client._apiVersion == "2023-09-01"
    assert client._service == "hunyuan"
    assert client.profile.disable_region_breaker is True
    assert client.profile.retryer.__class__.__name__ == "NoopRetryer"


def test_local_image_is_validated_and_encoded(tmp_path):
    from PIL import Image

    path = tmp_path / "source.png"
    Image.new("RGB", (256, 256)).save(path)
    req = core().build_request(model="3.1", image_path=str(path))
    assert req["ImageBase64"]
    assert "ImageUrl" not in req
    Image.new("RGB", (64, 64)).save(path)
    with pytest.raises(ValueError, match="resolution"):
        core().build_request(model="3.1", image_path=str(path))


def test_invalid_base64_rejected():
    with pytest.raises(ValueError, match="base64"):
        core().build_request(model="3.1", image_base64="not base64")


def test_submit_revalidates_public_request_before_network():
    c = core()
    sdk = Mock()
    client = c.GlobalClient(c.Config(), sdk_client=sdk)
    for body in [
        {"Prompt": "chair"},
        {"Model": "3.1", "Prompt": "chair", "GenerateType": "LowPoly"},
        {"Model": "3.0", "Prompt": "chair", "Unknown": 1},
    ]:
        with pytest.raises(ValueError):
            client.submit(body)
    assert sdk.call.call_count == 0


def test_wait_exhaustion_is_not_cancellation():
    c = core()
    sdk = Mock()
    sdk.call.return_value = json.dumps({"Response": {"Status": "RUN", "RequestId": "r"}})
    result = c.GlobalClient(c.Config(), sdk_client=sdk).wait(
        "job-1", max_queries=1, interval_seconds=0
    )
    assert result["polling_exhausted"] is True
    assert result["provider_response"]["Status"] == "RUN"
