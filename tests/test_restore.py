import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from typer import Exit

from catalyst_sdwan_lab.tasks.restore import (
    _controllers_have_device_template,
    _find_backup_root,
    _find_primary_manager_id,
    _g1_edge_image_version,
    _load_backup,
    _resolve_images,
)


class TestFindPrimaryManagerId:
    def _topology(self, nodes: list[dict], links: list[dict]) -> dict:
        return {"nodes": nodes, "links": links}

    def test_finds_manager_connected_to_external_via_eth0(self) -> None:
        topology = self._topology(
            nodes=[
                {"id": "n0", "node_definition": "cat-sdwan-manager"},
                {"id": "n5", "node_definition": "external_connector"},
            ],
            links=[{"n1": "n5", "n2": "n0", "i1": "i0", "i2": "i0"}],
        )
        assert _find_primary_manager_id(topology) == "n0"

    def test_link_reversed_still_found(self) -> None:
        topology = self._topology(
            nodes=[
                {"id": "n0", "node_definition": "cat-sdwan-manager"},
                {"id": "n5", "node_definition": "external_connector"},
            ],
            links=[{"n1": "n0", "n2": "n5", "i1": "i0", "i2": "i0"}],
        )
        assert _find_primary_manager_id(topology) == "n0"

    def test_secondary_manager_not_matched(self) -> None:
        topology = self._topology(
            nodes=[
                {"id": "n0", "node_definition": "cat-sdwan-manager"},
                {"id": "n1", "node_definition": "cat-sdwan-manager"},
                {"id": "n5", "node_definition": "external_connector"},
            ],
            links=[
                {"n1": "n5", "n2": "n0", "i1": "i0", "i2": "i0"},
                {"n1": "n1", "n2": "n3", "i1": "i2", "i2": "i0"},
            ],
        )
        assert _find_primary_manager_id(topology) == "n0"

    def test_non_eth0_link_not_matched(self) -> None:
        topology = self._topology(
            nodes=[
                {"id": "n0", "node_definition": "cat-sdwan-manager"},
                {"id": "n5", "node_definition": "external_connector"},
            ],
            links=[{"n1": "n5", "n2": "n0", "i1": "i0", "i2": "i1"}],
        )
        assert _find_primary_manager_id(topology) is None

    def test_no_external_connector_returns_none(self) -> None:
        topology = self._topology(
            nodes=[{"id": "n0", "node_definition": "cat-sdwan-manager"}],
            links=[],
        )
        assert _find_primary_manager_id(topology) is None

    def test_non_manager_connected_to_external_not_matched(self) -> None:
        topology = self._topology(
            nodes=[
                {"id": "n0", "node_definition": "cat-sdwan-controller"},
                {"id": "n5", "node_definition": "external_connector"},
            ],
            links=[{"n1": "n5", "n2": "n0", "i1": "i0", "i2": "i0"}],
        )
        assert _find_primary_manager_id(topology) is None


class TestFindBackupRoot:
    def test_topology_at_top_level(self, tmp_path: Path) -> None:
        (tmp_path / "topology.yaml").write_text("lab: {}")
        assert _find_backup_root(tmp_path) == tmp_path

    def test_topology_nested_in_single_wrapping_folder(self, tmp_path: Path) -> None:
        wrapped = tmp_path / "sdwan_lab_backup"
        wrapped.mkdir()
        (wrapped / "topology.yaml").write_text("lab: {}")
        assert _find_backup_root(tmp_path) == wrapped

    def test_falls_back_to_given_path_when_ambiguous(self, tmp_path: Path) -> None:
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        (tmp_path / "two" / "topology.yaml").write_text("lab: {}")
        assert _find_backup_root(tmp_path) == tmp_path

    def test_falls_back_to_given_path_when_nothing_found(self, tmp_path: Path) -> None:
        assert _find_backup_root(tmp_path) == tmp_path


class TestLoadBackup:
    def test_directory_backup_resolves_to_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backup_dir = tmp_path / "sdwan_lab_backup"
        backup_dir.mkdir()
        (backup_dir / "topology.yaml").write_text("lab: {}")
        (backup_dir / "manager_configs").mkdir()

        monkeypatch.chdir(tmp_path)
        _, manager_configs_dir, tmpdir = _load_backup(Path("sdwan_lab_backup"))

        assert manager_configs_dir.is_absolute()
        assert tmpdir is None


class TestControllersHaveDeviceTemplate:
    def test_no_attached_dir_returns_false(self, tmp_path: Path) -> None:
        assert _controllers_have_device_template(tmp_path) is False

    def test_no_vsmart_entries_returns_false(self, tmp_path: Path) -> None:
        attached = tmp_path / "device_templates" / "attached"
        attached.mkdir(parents=True)
        (attached / "edge_basic.json").write_text(json.dumps([{"personality": "vedge"}]))

        assert _controllers_have_device_template(tmp_path) is False

    def test_vsmart_entry_returns_true(self, tmp_path: Path) -> None:
        attached = tmp_path / "device_templates" / "attached"
        attached.mkdir(parents=True)
        (attached / "controller_basic.json").write_text(json.dumps([{"personality": "vsmart"}]))

        assert _controllers_have_device_template(tmp_path) is True


class TestG1EdgeImageVersion:
    def _node(self, uuid: str) -> dict:
        return {"node_definition": "cat-sdwan-edge", "configuration": f" - uuid : {uuid}\n"}

    def test_g1_edge_on_27_1_uses_g1_image(self) -> None:
        assert _g1_edge_image_version(self._node("C8K-ABC"), "27.01.01") == "g1-27.01.01"

    def test_g1_edge_below_27_1_unchanged(self) -> None:
        assert _g1_edge_image_version(self._node("C8K-ABC"), "26.02.01") == "26.02.01"

    def test_g2_edge_unchanged(self) -> None:
        assert _g1_edge_image_version(self._node("VG2-ABC"), "27.01.01") == "27.01.01"


class TestResolveImages:
    def _cml(self, images: dict[str, list[str]]) -> MagicMock:
        cml = MagicMock()
        cml.definitions.image_definitions_for_node_definition.side_effect = (
            lambda node_def: [{"id": i} for i in images.get(node_def, [])]
        )
        return cml

    def _edge(self, image: str, uuid: str = "C8K-ABC") -> dict:
        return {
            "node_definition": "cat-sdwan-edge",
            "image_definition": image,
            "configuration": f" - uuid : {uuid}\n",
        }

    def test_override_writes_resolved_id(self) -> None:
        cml = self._cml({"cat-sdwan-edge": ["cat-sdwan-edge-26.01.01"]})
        topology = {"nodes": [self._edge("cat-sdwan-edge-20.15.01")]}
        _resolve_images(cml, topology, None, "26.1.1")
        assert topology["nodes"][0]["image_definition"] == "cat-sdwan-edge-26.01.01"

    def test_override_uses_controller_fallback(self) -> None:
        cml = self._cml({"cat-sdwan-controller": ["cat-sdwan-controller-20.18.2"]})
        node = {
            "node_definition": "cat-sdwan-controller",
            "image_definition": "cat-sdwan-controller-20.15.1",
        }
        topology = {"nodes": [node]}
        _resolve_images(cml, topology, "20.18.2.1", None)
        assert node["image_definition"] == "cat-sdwan-controller-20.18.2"

    def test_g1_edge_override_on_27_1_uses_g1_image(self) -> None:
        cml = self._cml({
            "cat-sdwan-edge": ["cat-sdwan-edge-27.01.01", "cat-sdwan-edge-g1-27.01.01"],
        })
        g1, g2 = self._edge("cat-sdwan-edge-26.01.01"), self._edge("x", uuid="VG2-ABC")
        _resolve_images(cml, {"nodes": [g1, g2]}, None, "27.01.01")
        assert g1["image_definition"] == "cat-sdwan-edge-g1-27.01.01"
        assert g2["image_definition"] == "cat-sdwan-edge-27.01.01"

    def test_no_override_keeps_backed_up_id(self) -> None:
        tag = "cat-sdwan-edge-BLD_POLARIS_DEV_LATEST_20261012_003325"
        cml = self._cml({"cat-sdwan-edge": [tag]})
        topology = {"nodes": [self._edge(tag)]}
        _resolve_images(cml, topology, None, None)
        assert topology["nodes"][0]["image_definition"] == tag

    def test_no_override_missing_image_fails(self) -> None:
        cml = self._cml({"cat-sdwan-edge": []})
        with pytest.raises(Exit):
            _resolve_images(cml, {"nodes": [self._edge("cat-sdwan-edge-26.01.01")]}, None, None)
