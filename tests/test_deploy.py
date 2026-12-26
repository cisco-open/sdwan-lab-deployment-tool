import gzip
import io
import json
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer import Exit

from catalyst_sdwan_lab.manager_client import ManagerAPIError
from catalyst_sdwan_lab.tasks.deploy import (
    _TOPOLOGY_ENV,
    _attach_controller_template,
    _check_ip_free,
    _find_lab,
    _import_controller_templates,
    _restore_basic_configuration,
    _template_post_body,
)
from catalyst_sdwan_lab.tasks.utils import (
    _complete_initial_setup_workflow,
    configure_controller_network_settings,
    configure_manager,
    extract_org_name,
    get_controller_uuids,
    load_certs,
    onboard_control_components,
    parse_version,
    resolve_image,
    sign_device_cert,
)


def _make_serial_file(tmp_path: Path, org: str) -> Path:
    data = json.dumps({"organization": org}).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name="viptela_serial_file")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    path = tmp_path / "serial.viptela"
    with gzip.open(path, "wb") as gz:
        gz.write(buf.getvalue())
    return path


class TestExtractOrgName:
    def test_valid_file_returns_org(self, tmp_path: Path) -> None:
        assert extract_org_name(_make_serial_file(tmp_path, "MyOrg")) == "MyOrg"

    def test_missing_member_raises(self, tmp_path: Path) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w"):
            pass
        path = tmp_path / "serial.viptela"
        with gzip.open(path, "wb") as gz:
            gz.write(buf.getvalue())
        with pytest.raises(ValueError, match="viptela_serial_file not found"):
            extract_org_name(path)

    def test_missing_org_field_raises(self, tmp_path: Path) -> None:
        data = json.dumps({"other": "field"}).encode()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name="viptela_serial_file")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        path = tmp_path / "serial.viptela"
        with gzip.open(path, "wb") as gz:
            gz.write(buf.getvalue())
        with pytest.raises(ValueError, match="organization field missing"):
            extract_org_name(path)

    def test_invalid_gzip_raises(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.viptela"
        path.write_bytes(b"not gzip data")
        with pytest.raises(ValueError):
            extract_org_name(path)


class TestResolveImage:
    def _make_cml(self, available: list[str]) -> MagicMock:
        cml = MagicMock()
        cml.definitions.image_definitions_for_node_definition.return_value = [
            {"id": img_id} for img_id in available
        ]
        return cml

    def test_exact_match(self) -> None:
        cml = self._make_cml(["cat-sdwan-manager-20.15.1"])
        assert resolve_image(cml, "cat-sdwan-manager", "20.15.1") == "cat-sdwan-manager-20.15.1"

    def test_controller_strips_trailing_1(self) -> None:
        cml = self._make_cml(["cat-sdwan-controller-20.15.1"])
        result = resolve_image(cml, "cat-sdwan-controller", "20.15.1.1")
        assert result == "cat-sdwan-controller-20.15.1"

    def test_controller_decrements_patch(self) -> None:
        cml = self._make_cml(["cat-sdwan-controller-20.15.1"])
        result = resolve_image(cml, "cat-sdwan-controller", "20.15.2")
        assert result == "cat-sdwan-controller-20.15.1"

    @pytest.mark.parametrize(
        "node_type, requested, installed",
        [
            ("cat-sdwan-controller", "26.1.1.1", "26.01.01"),
            ("cat-sdwan-controller", "26.01.01.01", "26.01.01"),
            ("cat-sdwan-validator", "26.01.01.01", "26-01-01"),
            ("cat-sdwan-validator", "26.01.01.02", "26-01-01-01"),
            ("cat-sdwan-validator", "26.1.2", "26-01-01"),
            ("cat-sdwan-controller", "26.01.02", "26.01.01"),
        ],
    )
    def test_zero_padded_fallback(self, node_type: str, requested: str, installed: str) -> None:
        image_id = f"{node_type}-{installed}"
        assert resolve_image(self._make_cml([image_id]), node_type, requested) == image_id

    def test_padded_exact_version_precedes_fallback(self) -> None:
        cml = self._make_cml(["cat-sdwan-controller-26.1.1", "cat-sdwan-controller-26-01-02"])
        result = resolve_image(cml, "cat-sdwan-controller", "26.1.2")
        assert result == "cat-sdwan-controller-26-01-02"

    def test_manager_no_fallback_exits(self) -> None:
        cml = self._make_cml(["cat-sdwan-manager-20.15.1"])
        with pytest.raises(Exit):
            resolve_image(cml, "cat-sdwan-manager", "20.15.2")

    def test_dash_separated_version(self) -> None:
        cml = self._make_cml(["cat-sdwan-manager-20-18-2-1"])
        assert resolve_image(cml, "cat-sdwan-manager", "20.18.2.1") == "cat-sdwan-manager-20-18-2-1"

    def test_no_available_images_exits(self) -> None:
        cml = self._make_cml([])
        with pytest.raises(Exit):
            resolve_image(cml, "cat-sdwan-manager", "20.15.1")


class TestTemplatePostBody:
    def test_strips_metadata(self) -> None:
        raw = {
            "templateId": "abc", "@rid": 1, "createdBy": "admin",
            "createdOn": 1234, "lastUpdatedBy": "admin", "lastUpdatedOn": 5678,
            "templateName": "foo",
        }
        result = _template_post_body(raw)
        stripped = (
            "templateId", "@rid", "createdBy", "createdOn", "lastUpdatedBy", "lastUpdatedOn"
        )
        for key in stripped:
            assert key not in result
        assert result["templateName"] == "foo"

    def test_sets_factory_default_false(self) -> None:
        assert _template_post_body({})["factoryDefault"] is False

    def test_sets_readonly_false(self) -> None:
        assert _template_post_body({})["readonly"] is False


class TestCompleteInitialSetupWorkflow:
    def test_already_complete_does_nothing(self) -> None:
        client = MagicMock()
        client.get_workflows.return_value = [{"id": "wf1", "userContext": {"complete": True}}]
        _complete_initial_setup_workflow(client)
        client.create_workflow.assert_not_called()
        client.update_workflow.assert_not_called()

    def test_existing_incomplete_updates(self) -> None:
        client = MagicMock()
        client.get_workflows.return_value = [{"id": "wf1", "userContext": {"complete": False}}]
        _complete_initial_setup_workflow(client)
        client.create_workflow.assert_not_called()
        client.update_workflow.assert_called_once()
        assert client.update_workflow.call_args[0][2]["complete"] is True

    def test_no_existing_creates_then_updates(self) -> None:
        client = MagicMock()
        client.get_workflows.return_value = []
        client.create_workflow.return_value = "new-id"
        _complete_initial_setup_workflow(client)
        client.create_workflow.assert_called_once()
        assert client.update_workflow.call_args[0][0] == "new-id"


class TestConfigureManager:
    def test_skips_org_if_already_set(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "ExistingOrg"
        configure_manager(client, "20.15.1", "NewOrg", "chain")
        client.settings_organization.assert_not_called()

    def test_sets_org_if_none(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = None
        configure_manager(client, "20.15.1", "NewOrg", "chain")
        client.settings_organization.assert_called_once_with("NewOrg")

    def test_initial_setup_called_for_v26(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        client.get_workflows.return_value = [{"id": "wf", "userContext": {"complete": True}}]
        configure_manager(client, "26.1.1", "Org", "chain")
        client.get_workflows.assert_called_once()

    def test_initial_setup_skipped_below_v26(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        configure_manager(client, "20.15.1", "Org", "chain")
        client.get_workflows.assert_not_called()

    def test_enterprise_pki_sets_cert_and_rootca(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        configure_manager(client, "20.15.1", "Org", "my-chain", pki="enterprise")
        client.settings_certificate.assert_called_once_with("enterprise")
        client.settings_enterprise_rootca.assert_called_once_with("my-chain")

    def test_cisco_pki_calls_cisco_cert_settings(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        with patch("catalyst_sdwan_lab.tasks.utils._ensure_cisco_services"):
            configure_manager(client, "20.15.1", "Org", "chain", pki="cisco")
        client.settings_certificate.assert_called_once_with(
            "cisco", validity_period="1Y", retrieve_interval="1"
        )

    def test_cisco_pki_skips_enterprise_rootca(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        with patch("catalyst_sdwan_lab.tasks.utils._ensure_cisco_services"):
            configure_manager(client, "20.15.1", "Org", "chain", pki="cisco")
        client.settings_enterprise_rootca.assert_not_called()

    def test_proxy_ip_calls_settings_proxy(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        configure_manager(
            client, "20.15.1", "Org", "chain",
            proxy_ip="proxy.example.com", proxy_port="8080", no_proxy="*.internal",
        )
        client.settings_proxy.assert_called_once_with("proxy.example.com", "8080", "*.internal")

    def test_no_proxy_when_proxy_ip_empty(self) -> None:
        client = MagicMock()
        client.get_organization.return_value = "Org"
        configure_manager(client, "20.15.1", "Org", "chain")
        client.settings_proxy.assert_not_called()


class TestOnboardControlComponents:
    _V4_COMPONENTS = [("172.16.0.201", "vbond"), ("172.16.0.101", "vsmart")]

    def _make_client(self, pending_ips: list[str] = []) -> MagicMock:
        client = MagicMock()
        controllers = [
            {"personality": "vsmart", "deviceIP": ip, "serialNumber": "No certificate installed"}
            for ip in pending_ips
        ]
        client.get_controllers.return_value = controllers
        return client

    def test_adds_both_components(self) -> None:
        client = self._make_client()
        onboard_control_components(client, MagicMock(), self._V4_COMPONENTS, on_status=MagicMock())
        assert client.add_controller.call_count == 2

    def test_skips_on_already_exists_error(self) -> None:
        client = self._make_client()
        client.add_controller.side_effect = ManagerAPIError("Device UUID already exists")
        onboard_control_components(client, MagicMock(), self._V4_COMPONENTS, on_status=MagicMock())
        client.add_controller.assert_called()

    def test_raises_on_other_api_error(self) -> None:
        client = self._make_client()
        client.add_controller.side_effect = ManagerAPIError("some other error")
        with pytest.raises(ManagerAPIError):
            onboard_control_components(client, MagicMock(), self._V4_COMPONENTS, on_status=MagicMock())

    def test_always_fetches_controllers_for_signing(self) -> None:
        client = self._make_client()
        onboard_control_components(client, MagicMock(), self._V4_COMPONENTS, on_status=MagicMock())
        client.get_controllers.assert_called_once()

    def test_pki_passed_to_sign_device_cert(self) -> None:
        client = self._make_client(pending_ips=["172.16.0.101"])
        with patch("catalyst_sdwan_lab.tasks.utils.sign_device_cert") as mock_sign:
            onboard_control_components(
                client, MagicMock(), self._V4_COMPONENTS, on_status=MagicMock(), pki="cisco"
            )
        mock_sign.assert_called_once()
        assert mock_sign.call_args.kwargs["pki"] == "cisco"


class TestRestoreBasicConfiguration:
    def test_skips_if_both_groups_present(self) -> None:
        client = MagicMock()
        client.get_config_groups.return_value = [
            {"name": "edge_basic"}, {"name": "sdrouting_basic"}
        ]
        _restore_basic_configuration(client, "v4")
        client.import_configuration.assert_not_called()

    def test_imports_if_edge_basic_missing(self) -> None:
        client = MagicMock()
        client.get_config_groups.return_value = [{"name": "sdrouting_basic"}]
        client.import_configuration.return_value = "task-1"
        _restore_basic_configuration(client, "v4")
        client.import_configuration.assert_called_once()

    def test_imports_if_sdrouting_basic_missing(self) -> None:
        client = MagicMock()
        client.get_config_groups.return_value = [{"name": "edge_basic"}]
        client.import_configuration.return_value = "task-1"
        _restore_basic_configuration(client, "v4")
        client.import_configuration.assert_called_once()

    def test_imports_if_missing(self) -> None:
        client = MagicMock()
        client.get_config_groups.return_value = [{"name": "other"}]
        client.import_configuration.return_value = "task-1"
        _restore_basic_configuration(client, "v4")
        client.import_configuration.assert_called_once()
        client.wait_for_task.assert_called_once_with("task-1")


class TestImportControllerTemplates:
    def test_skips_if_present_and_returns_id(self) -> None:
        client = MagicMock()
        client.get_device_templates.return_value = [
            {"templateName": "controller_basic", "templateId": "existing-id"}
        ]
        assert _import_controller_templates(client, "v4") == "existing-id"
        client.create_feature_template.assert_not_called()

    def test_creates_templates_and_returns_id(self, tmp_path: Path) -> None:
        client = MagicMock()
        client.get_device_templates.return_value = []
        client.create_feature_template.return_value = "new-feat-id"
        client.create_device_template.return_value = "new-dev-id"

        common = tmp_path / "feature" / "common"
        common.mkdir(parents=True)
        (tmp_path / "feature" / "v4").mkdir(parents=True)
        feat = {"templateId": "old-feat-id", "templateName": "feat"}
        (common / "feat.json").write_text(json.dumps(feat))
        device = {"templateId": "old-dev-id", "templateName": "controller_basic",
                  "subTemplates": [{"templateId": "old-feat-id"}]}
        (tmp_path / "device_template.json").write_text(json.dumps(device))

        with patch("catalyst_sdwan_lab.tasks.deploy.CONTROLLER_TEMPLATES_DIR", tmp_path):
            result = _import_controller_templates(client, "v4")

        assert result == "new-dev-id"
        client.create_feature_template.assert_called_once()
        client.create_device_template.assert_called_once()


class TestAttachControllerTemplate:
    def _controller(self, *, has_template: bool, ip: str = "172.16.0.101") -> dict:
        return {"personality": "vsmart", "template": "t" if has_template else None,
                "deviceIP": ip, "uuid": "uuid-1"}

    def test_skips_if_all_have_template(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [self._controller(has_template=True)]
        _attach_controller_template(client, "v4", "tmpl-id")
        client.attach_device_template.assert_not_called()

    def test_v4_payload_has_ipv4_only(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [self._controller(has_template=False)]
        client.attach_device_template.return_value = "task-1"
        _attach_controller_template(client, "v4", "tmpl-id")
        device = client.attach_device_template.call_args[0][1][0]
        assert device["//system/system-ip"] == "100.0.0.101"
        assert device["/0/eth1/interface/ip/address"] == "172.16.0.101/24"
        assert "/0/eth1/interface/ipv6/address" not in device

    def test_v6_payload_has_ipv6_only(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [
            self._controller(has_template=False, ip="fc00:172:16::101")
        ]
        client.attach_device_template.return_value = "task-1"
        _attach_controller_template(client, "v6", "tmpl-id")
        device = client.attach_device_template.call_args[0][1][0]
        assert device["//system/system-ip"] == "100.0.0.101"
        assert device["/0/eth1/interface/ipv6/address"] == "fc00:172:16::101/64"
        assert "/0/eth1/interface/ip/address" not in device

    def test_dual_payload_has_both(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [self._controller(has_template=False)]
        client.attach_device_template.return_value = "task-1"
        _attach_controller_template(client, "dual", "tmpl-id")
        device = client.attach_device_template.call_args[0][1][0]
        assert "/0/eth1/interface/ip/address" in device
        assert "/0/eth1/interface/ipv6/address" in device


class TestGetControllerUuids:
    def _device(self, personality: str, ip: str, uuid: str) -> dict:
        return {"personality": personality, "deviceIP": ip, "uuid": uuid}

    def test_filters_to_vsmart_only(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [
            self._device("vsmart", "100.0.0.101", "uuid-1"),
            self._device("vbond", "100.0.0.201", "uuid-2"),
        ]
        assert get_controller_uuids(client) == ["uuid-1"]

    def test_filters_by_controller_ips_when_given(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [
            self._device("vsmart", "100.0.0.101", "uuid-1"),
            self._device("vsmart", "100.0.0.102", "uuid-2"),
        ]
        assert get_controller_uuids(client, {"100.0.0.102"}) == ["uuid-2"]


class TestConfigureControllerNetworkSettings:
    def test_skips_if_no_controllers(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = []
        configure_controller_network_settings(client)
        client.convert_control_component_to_settings.assert_not_called()
        client.configure_control_component_network_settings.assert_not_called()
        client.deploy_control_component_settings.assert_not_called()

    def test_configures_and_deploys_to_matching_controllers(self) -> None:
        client = MagicMock()
        client.get_controllers.return_value = [
            {"personality": "vsmart", "deviceIP": "100.0.0.101", "uuid": "uuid-1"},
        ]
        client.deploy_control_component_settings.return_value = "task-1"
        configure_controller_network_settings(client, {"100.0.0.101"})
        client.convert_control_component_to_settings.assert_called_once_with("uuid-1")
        client.configure_control_component_network_settings.assert_called_once()
        client.deploy_control_component_settings.assert_called_once_with(["uuid-1"])
        client.wait_for_task.assert_called_once_with("task-1")


class TestParseVersion:
    def test_full_version(self) -> None:
        assert parse_version("20.18.2") == (20, 18, 2)

    def test_short_version_defaults_patch(self) -> None:
        assert parse_version("20.15") == (20, 15, 0)

    def test_garbage_falls_back_to_zero(self) -> None:
        assert parse_version("not-a-version") == (0, 0, 0)


class TestCheckIpFree:
    def test_exits_if_ip_in_use(self) -> None:
        with patch("subprocess.call", return_value=0):
            with pytest.raises(Exit):
                _check_ip_free("10.0.0.1")

    def test_passes_if_ip_free(self) -> None:
        with patch("subprocess.call", return_value=1):
            _check_ip_free("10.0.0.1")


class TestLoadCerts:
    def test_exits_if_file_missing(self, tmp_path: Path) -> None:
        (tmp_path / "signCA.pem").write_text("cert")
        (tmp_path / "signCA.key").write_text("key")
        with patch("catalyst_sdwan_lab.tasks.utils.CERTS_DIR", tmp_path):
            with pytest.raises(Exit):
                load_certs()

    def test_loads_all_certs(self, tmp_path: Path) -> None:
        (tmp_path / "signCA.pem").write_text("cert-content")
        (tmp_path / "signCA.key").write_text("key-content")
        (tmp_path / "chainCA.pem").write_text("chain-content")
        with patch("catalyst_sdwan_lab.tasks.utils.CERTS_DIR", tmp_path):
            certs = load_certs()
        assert certs.cert == "cert-content"
        assert certs.key == "key-content"
        assert certs.chain == "chain-content"


class TestFindLab:
    def test_finds_matching_lab(self) -> None:
        cml = MagicMock()
        lab = MagicMock()
        lab.notes = "manager_external_ip = 10.0.0.1:8443\nother"
        cml.all_labs.return_value = [lab]
        _find_lab(cml, "10.0.0.1", 8443)

    def test_exits_if_ip_does_not_match(self) -> None:
        cml = MagicMock()
        lab = MagicMock()
        lab.notes = "manager_external_ip = 10.0.0.2:8443"
        cml.all_labs.return_value = [lab]
        with pytest.raises(Exit):
            _find_lab(cml, "10.0.0.1", 8443)

    def test_exits_if_no_labs(self) -> None:
        cml = MagicMock()
        cml.all_labs.return_value = []
        with pytest.raises(Exit):
            _find_lab(cml, "10.0.0.1", 8443)


class TestSignDeviceCert:
    def test_enterprise_generates_signs_and_installs(self) -> None:
        client = MagicMock()
        client.generate_csr.return_value = ("---CSR---", "uuid-1")
        client.install_signed_cert.return_value = "task-1"
        certs = MagicMock()
        with patch("catalyst_sdwan_lab.tasks.utils.sign_csr", return_value="---CERT---"):
            sign_device_cert(client, certs, "172.16.0.101")
        client.generate_csr.assert_called_once_with("172.16.0.101")
        client.install_signed_cert.assert_called_once_with("---CERT---")
        client.wait_for_task.assert_called_once_with("task-1")

    def test_cisco_returns_when_cert_installed(self) -> None:
        client = MagicMock()
        client.generate_csr.return_value = ("---CSR---", "uuid-101")
        client.get_controllers.return_value = [
            {"uuid": "uuid-101", "certInstallStatus": "Installed"}
        ]
        with patch("time.sleep"):
            sign_device_cert(client, MagicMock(), "172.16.0.101", pki="cisco")
        client.install_signed_cert.assert_not_called()
        client.get_controllers.assert_called_once()

    def test_cisco_raises_on_timeout(self) -> None:
        client = MagicMock()
        client.generate_csr.return_value = ("---CSR---", "uuid-101")
        client.get_controllers.return_value = [
            {"uuid": "uuid-101", "certInstallStatus": "Pending"}
        ]
        with patch("time.sleep"), patch("time.time", side_effect=[0, 0, 301]):
            with pytest.raises(ManagerAPIError, match="Certificate not installed"):
                sign_device_cert(client, MagicMock(), "172.16.0.101", pki="cisco")

    def test_enterprise_wraps_connection_error(self) -> None:
        import requests
        client = MagicMock()
        client.generate_csr.side_effect = requests.exceptions.ConnectionError("down")
        with pytest.raises(ManagerAPIError, match="Certificate signing failed"):
            sign_device_cert(client, MagicMock(), "172.16.0.101")


class TestBaseTopologyResources:
    @staticmethod
    def _render(**kwargs: object) -> dict:
        topology = _TOPOLOGY_ENV.get_template("cml-base-topology.j2").render(
            title="lab",
            manager_num="1",
            controller_num="01",
            validator_num="01",
            **kwargs,
        )
        return yaml.safe_load(topology)

    @staticmethod
    def _node(topology: dict, label: str) -> dict:
        return next(n for n in topology["nodes"] if n["label"] == label)

    def test_defaults_to_image_values(self) -> None:
        topology = self._render()
        for label in ("Manager01", "Controller01", "Validator01"):
            node = self._node(topology, label)
            assert node["cpus"] is None
            assert node["ram"] is None

    def test_overrides_applied_per_role(self) -> None:
        topology = self._render(
            manager_cpus=8,
            manager_ram=32768,
            controller_cpus=2,
            controller_ram=4096,
            validator_cpus=3,
            validator_ram=5120,
        )
        manager = self._node(topology, "Manager01")
        assert (manager["cpus"], manager["ram"]) == (8, 32768)
        controller = self._node(topology, "Controller01")
        assert (controller["cpus"], controller["ram"]) == (2, 4096)
        validator = self._node(topology, "Validator01")
        assert (validator["cpus"], validator["ram"]) == (3, 5120)

    def test_partial_override_leaves_others_default(self) -> None:
        topology = self._render(manager_ram=32768)
        manager = self._node(topology, "Manager01")
        assert manager["ram"] == 32768
        assert manager["cpus"] is None
        assert self._node(topology, "Controller01")["ram"] is None

    def test_infra_nodes_unaffected(self) -> None:
        topology = self._render(manager_cpus=8, manager_ram=32768)
        for label in ("VPN0", "Gateway", "INET", "MPLS"):
            node = self._node(topology, label)
            assert node["cpus"] is None
            assert node["ram"] is None
