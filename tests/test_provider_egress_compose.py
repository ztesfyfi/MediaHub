from pathlib import Path

import yaml


def test_provider_runner_has_no_direct_uplink():
    compose = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]
    networks = compose["networks"]

    assert networks["provider-control"]["internal"] is True
    assert networks["provider-egress"]["internal"] is True
    assert networks["provider-uplink"]["driver"] == "bridge"

    runner_networks = set(services["provider-runner"]["networks"])
    gateway_networks = set(services["provider-egress-gateway"]["networks"])

    assert runner_networks == {"provider-control", "provider-egress"}
    assert "provider-uplink" not in runner_networks
    assert gateway_networks == {"provider-egress", "provider-uplink"}
    assert services["provider-runner"]["depends_on"]["provider-egress-gateway"]["condition"] == "service_healthy"


def test_provider_egress_defaults_to_fail_closed_allowlist():
    compose = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))
    gateway = compose["services"]["provider-egress-gateway"]

    assert gateway["environment"]["PROVIDER_EGRESS_ALLOWED_DOMAINS"] == "${PROVIDER_EGRESS_ALLOWED_DOMAINS:-}"
    assert gateway["read_only"] is True
    assert gateway["cap_drop"] == ["ALL"]
    assert gateway["security_opt"] == ["no-new-privileges:true"]
