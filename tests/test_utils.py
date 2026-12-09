import gzip
import json
import tarfile
from pathlib import Path

import pytest

from catalyst_sdwan_lab.tasks.utils import (
    G1_SERIAL_FILE,
    G2_SERIAL_FILE,
    _normalize_version,
    default_serial_file,
    extract_org_name,
    g1_image_version,
    node_config_text,
)


@pytest.mark.parametrize(
    "version, expected",
    [
        ("26.1.1", "26.01.01"),
        ("17.15.3a", "17.15.03a"),
        ("26.01.01", "26.01.01"),
        ("17.06.06a", "17.06.06a"),
        ("17.9.4a", "17.09.04a"),
        ("20.15.1", "20.15.01"),
    ],
)
def test_normalize_version(version: str, expected: str) -> None:
    assert _normalize_version(version) == expected


def test_node_config_text_string() -> None:
    assert node_config_text({"configuration": "uuid : abc-123"}) == "uuid : abc-123"


def test_node_config_text_list() -> None:
    node = {"configuration": [{"name": "Main", "content": "uuid : abc-123"}]}
    assert node_config_text(node) == "uuid : abc-123"


def test_node_config_text_empty_list() -> None:
    assert node_config_text({"configuration": []}) == ""


def test_node_config_text_missing() -> None:
    assert node_config_text({}) == ""


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("20.15.1", G1_SERIAL_FILE),
        ("26.1.1", G1_SERIAL_FILE),
        ("27.1.1", G2_SERIAL_FILE),
        ("27.01.01", G2_SERIAL_FILE),
        ("28.1.1", G2_SERIAL_FILE),
    ],
)
def test_default_serial_file(version: str, expected: Path) -> None:
    assert default_serial_file(version) == expected


def _chassis(path: Path) -> set[str]:
    with gzip.open(path, "rb") as gz, tarfile.open(fileobj=gz) as tar:
        member = tar.extractfile("viptela_serial_file")
        assert member is not None
        return {c["chassis"] for c in json.loads(member.read())["chassis_list"]}


def test_g2_serial_file_extends_default() -> None:
    g1, g2 = _chassis(G1_SERIAL_FILE), _chassis(G2_SERIAL_FILE)
    assert g1 <= g2
    assert any(c.startswith("VG2-") for c in g2)
    assert not any(c.startswith("VG2-") for c in g1)
    assert extract_org_name(G2_SERIAL_FILE) == extract_org_name(G1_SERIAL_FILE)


@pytest.mark.parametrize(
    ("version", "expected"),
    [("26.02.01", "26.02.01"), ("17.15.1", "17.15.1"), ("27.01.01", "g1-27.01.01")],
)
def test_g1_image_version(version: str, expected: str) -> None:
    assert g1_image_version(version) == expected
