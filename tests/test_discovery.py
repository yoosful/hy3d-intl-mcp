import importlib
import importlib.util
import json
from unittest.mock import Mock

import pytest


def discovery():
    assert importlib.util.find_spec("hy3d_intl.discovery") is not None, "Discovery not implemented"
    return importlib.import_module("hy3d_intl.discovery")


def model(model_id, regions=None):
    return {
        "ModelId": model_id,
        "DisplayName": model_id,
        "Status": "online",
        "ModelAccessInfo": {
            "ModelSiteRegions": [{"Site": "international", "Regions": regions or ["ap-singapore"]}]
        },
        "ModelAPIInfo": {"Reference": "https://example.com/api"},
        "Description": "private marker must not be returned",
        "ExtraAccountField": "private-marker",
    }


def test_offline_snapshot_has_current_platform_catalog_without_account_claims():
    report = discovery().list_models()
    rows = report["models"]
    assert len(rows) == 12
    assert {
        "hy-3d-3.6",
        "hy-3d-texture-3.6",
        "hy-3d-polygen-image-3.0",
        "hy-3d-polygen-mesh-3.0",
    } <= {r["model_id"] for r in rows}
    assert "hy-3d-3.0" not in {r["model_id"] for r in rows}
    assert report["live_api_called"] is False
    assert report["source"] == "packaged_snapshot"
    assert all(r["account_access"] is None for r in rows)
    assert all(r["generation_adapter"] == "not_implemented" for r in rows)


def test_live_catalog_filters_prefix_without_a_fixed_allowlist():
    d = discovery()
    run = Mock(
        return_value={
            "ModelSet": [model("hy-3d-future"), model("hy-world2-scene"), model("tripo-3d-p1")],
            "TotalCount": 3,
        }
    )
    report = d.list_models(live=True, runner=run)
    assert [r["model_id"] for r in report["models"]] == ["hy-3d-future"]
    assert "private-marker" not in json.dumps(report)
    assert "private marker" not in json.dumps(report)
    cmd = run.call_args.args[0]
    assert cmd[:3] == ["thcli", "models", "list"]
    assert cmd[cmd.index("--site") + 1] == "intl"
    assert cmd[cmd.index("--region") + 1] == "ap-singapore"
    assert "--ids" not in cmd


def test_models_and_endpoints_are_fully_paginated():
    d = discovery()
    records = [model(f"hy-3d-{i}") for i in range(101)]
    endpoints = [{"ModelId": "hy-3d-100", "Status": "ACTIVE", "PaymentEnabled": True}]
    seen = []

    def run(cmd):
        seen.append(cmd)
        offset = int(cmd[cmd.index("--offset") + 1])
        if cmd[1] == "models":
            return {"ModelSet": records[offset : offset + 100], "TotalCount": len(records)}
        return {"ModelEndpointSet": endpoints, "TotalCount": 1}

    report = d.list_models(live=True, check_access=True, runner=run)
    assert len(report["models"]) == 101
    assert len(seen) == 3
    row = next(r for r in report["models"] if r["model_id"] == "hy-3d-100")
    assert row["account_access"]["readiness"] == "active_postpaid"
    assert all(c[1:3] in [["models", "list"], ["endpoint", "list"]] for c in seen)


def test_account_access_requires_live():
    with pytest.raises(ValueError, match="live"):
        discovery().list_models(check_access=True)


def test_unsupported_site_region_is_not_marked_accessible():
    d = discovery()
    row = model("hy-3d-cn-only")
    row["ModelAccessInfo"]["ModelSiteRegions"] = [{"Site": "domestic", "Regions": ["ap-guangzhou"]}]
    report = d.list_models(
        live=True, runner=Mock(return_value={"ModelSet": [row], "TotalCount": 1})
    )
    assert report["models"][0]["region_supported"] is False


def test_incomplete_pagination_fails_closed():
    with pytest.raises(ValueError, match="pagination"):
        discovery().list_models(
            live=True, runner=Mock(return_value={"ModelSet": [], "TotalCount": 1})
        )


def test_missing_total_and_wrong_response_fields_fail_closed():
    for response in [{"ModelSet": []}, {"ModelSet": [], "TotalCount": -1}, {"Error": "denied"}]:
        with pytest.raises(ValueError):
            discovery().list_models(live=True, runner=Mock(return_value=response))


def test_profile_is_an_argument_not_a_shell_command():
    run = Mock(return_value={"ModelSet": [], "TotalCount": 0})
    profile = "test; echo NOT_EXECUTED"
    discovery().list_models(live=True, profile=profile, runner=run)
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("--profile") + 1] == profile


def test_readiness_does_not_claim_live_generation_and_omits_private_fields():
    d = discovery()
    endpoints = [
        {
            "ModelId": "hy-3d-a",
            "Status": "ACTIVE",
            "PaymentEnabled": True,
            "EndpointId": "private-id",
            "EndpointName": "private-name",
        },
        {
            "ModelId": "hy-3d-b",
            "Status": "ACTIVE",
            "PaymentEnabled": False,
            "ChargeDetail": json.dumps(
                {
                    "FreeQuota": {
                        "TotalQuota": 100,
                        "UsedQuota": 25,
                        "ExpireTime": "2099-01-01T00:00:00Z",
                    }
                }
            ),
        },
        {"ModelId": "hy-3d-c", "Status": "VIRTUAL", "PaymentEnabled": False},
        {
            "ModelId": "hy-3d-d",
            "Status": "ACTIVE",
            "PaymentEnabled": False,
            "ChargeDetail": json.dumps(
                {
                    "FreeQuota": {
                        "TotalQuota": 100,
                        "UsedQuota": 0,
                        "ExpireTime": "2000-01-01T00:00:00Z",
                    }
                }
            ),
        },
    ]

    def run(cmd):
        return (
            {"ModelSet": [model(f"hy-3d-{x}") for x in "abcd"], "TotalCount": 4}
            if cmd[1] == "models"
            else {"ModelEndpointSet": endpoints, "TotalCount": 4}
        )

    report = d.list_models(live=True, check_access=True, runner=run)
    rows = {r["model_id"]: r for r in report["models"]}
    assert rows["hy-3d-a"]["account_access"]["readiness"] == "active_postpaid"
    assert rows["hy-3d-b"]["account_access"]["readiness"] == "active_quota_only"
    assert rows["hy-3d-b"]["account_access"]["free_credits_remaining"] == 75
    assert rows["hy-3d-c"]["account_access"]["readiness"] == "not_activated"
    assert rows["hy-3d-d"]["account_access"]["readiness"] == "active_no_confirmed_funding"
    assert all(not r["account_access"]["inference_verified"] for r in rows.values())
    assert "private-id" not in json.dumps(report)
    assert "private-name" not in json.dumps(report)


def test_missing_thcli_has_actionable_error(monkeypatch):
    d = discovery()
    monkeypatch.setattr(d.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="thcli"):
        d.list_models(live=True)


def test_command_errors_do_not_expose_raw_secrets(monkeypatch):
    d = discovery()
    monkeypatch.setattr(d.shutil, "which", lambda name: "/mock/thcli")
    monkeypatch.setattr(
        d.subprocess,
        "run",
        Mock(return_value=Mock(returncode=1, stdout="secret-marker", stderr="secret-marker")),
    )
    with pytest.raises(ValueError) as exc:
        d.list_models(live=True)
    assert "secret-marker" not in str(exc.value)


def test_capabilities_distinguish_legacy_from_current_tokenhub():
    core = importlib.import_module("hy3d_intl.core")
    report = core.capabilities()
    assert report["generation_backend"] == "legacy_global_pro"
    assert report["tokenhub_catalog"]["source"] == "packaged_snapshot"
    assert {r["model"] for r in report["models"]} == {"3.0", "3.1"}
    with pytest.raises(ValueError):
        core.build_request(model="hy-3d-3.6", image_url="https://example.com/a.png")


def test_cli_snapshot_and_live_access_forwarding(monkeypatch, capsys):
    cli = importlib.import_module("hy3d_intl.cli")
    assert cli.main(["models"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "packaged_snapshot"
    fake = Mock(return_value={"models": [], "source": "live"})
    monkeypatch.setattr(cli, "list_models", fake)
    assert cli.main(["models", "--live", "--check-access", "--region", "ap-singapore"]) == 0
    assert fake.call_args.kwargs["live"] is True
    assert fake.call_args.kwargs["check_access"] is True


def test_mcp_discovery_is_read_only_async():
    import anyio

    server = importlib.import_module("hy3d_intl.server")
    tools = {t.name: t for t in anyio.run(server.mcp.list_tools)}
    assert "hy3d_list_models" in tools
    assert tools["hy3d_list_models"].annotations.readOnlyHint is True


def test_endpoint_pagination_checks_later_page_without_leaking_names():
    d = discovery()
    endpoints = [
        {"ModelId": "other-model", "Status": "ACTIVE", "EndpointName": "private"}
        for _ in range(100)
    ]
    endpoints.append({"ModelId": "hy-3d-3.6", "Status": "ACTIVE", "PaymentEnabled": True})
    commands = []

    def run(cmd):
        commands.append(cmd)
        if cmd[1] == "models":
            return {"ModelSet": [model("hy-3d-3.6")], "TotalCount": 1}
        offset = int(cmd[cmd.index("--offset") + 1])
        return {"ModelEndpointSet": endpoints[offset : offset + 100], "TotalCount": 101}

    report = d.list_models(live=True, check_access=True, runner=run)
    assert len(commands) == 3
    assert report["models"][0]["account_access"]["readiness"] == "active_postpaid"
    assert "private" not in json.dumps(report)


def test_unknown_region_metadata_remains_unknown():
    d = discovery()
    row = model("hy-3d-3.6")
    row.pop("ModelAccessInfo")

    def run(cmd):
        return (
            {"ModelSet": [row], "TotalCount": 1}
            if cmd[1] == "models"
            else {
                "ModelEndpointSet": [
                    {"ModelId": "hy-3d-3.6", "Status": "ACTIVE", "PaymentEnabled": True}
                ],
                "TotalCount": 1,
            }
        )

    report = d.list_models(live=True, check_access=True, runner=run)
    assert report["models"][0]["region_supported"] is None
    assert report["models"][0]["account_access"]["readiness"] == "region_metadata_unknown"


def test_snapshot_discovery_works_without_legacy_region_environment(monkeypatch, capsys):
    cli = importlib.import_module("hy3d_intl.cli")
    monkeypatch.setenv("TENCENTCLOUD_REGION", "ap-guangzhou")
    assert cli.main(["models"]) == 0
    assert json.loads(capsys.readouterr().out)["region"] == "ap-singapore"
