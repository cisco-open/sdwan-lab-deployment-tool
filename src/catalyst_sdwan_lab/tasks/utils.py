import datetime
import gzip
import hashlib
import json
import logging
import os
import re
import tarfile
import time
import webbrowser
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx2
import requests
import typer
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.types import CertificateIssuerPrivateKeyTypes
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TaskID, TextColumn
from virl2_client import ClientLibrary
from virl2_client.exceptions import APIError
from virl2_client.models.lab import Lab

from catalyst_sdwan_lab.manager_client import ManagerAPIError, ManagerClient

console = Console()
log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
CERTS_DIR = DATA_DIR / "certs"
CML_DEPLOY_TEMPLATES_DIR = DATA_DIR / "cml_lab_definition" / "deploy"
CML_BACKUP_TEMPLATES_DIR = DATA_DIR / "cml_lab_definition" / "backup"
CML_NODES_DEFINITION_DIR = DATA_DIR / "cml_nodes_definition"
MANAGER_CONFIGS_DIR = DATA_DIR / "manager_configs"
CONTROLLER_TEMPLATES_DIR = MANAGER_CONFIGS_DIR / "controller_templates"
G1_SERIAL_FILE = DATA_DIR / "serial_files" / "serialFile-g1.viptela"
G2_SERIAL_FILE = DATA_DIR / "serial_files" / "serialFile-g2.viptela"

SDWAN_CTRL_NODE_DEFS: frozenset[str] = frozenset({
    "cat-sdwan-manager",
    "cat-sdwan-controller",
    "cat-sdwan-validator",
})
SDWAN_ALL_NODE_DEFS: tuple[str, ...] = (
    "cat-sdwan-manager",
    "cat-sdwan-controller",
    "cat-sdwan-validator",
    "cat-sdwan-edge",
)


MIN_CML_VERSION = (2, 9)


def connect_cml(cml_host: str, cml_user: str, cml_password: str) -> ClientLibrary:
    try:
        # virl2-client's own check raises an opaque InitializationError on old CML;
        # verify_cml_version reports the minimum clearly instead.
        cml = ClientLibrary(
            cml_host,
            username=cml_user,
            password=cml_password,
            ssl_verify=False,
            check_version=False,
        )
        cml.system_info()
    except httpx2.TransportError as e:
        log.error("Cannot reach CML at %s: %s", cml_host, e)
        raise typer.Exit(1)
    except APIError:
        log.error("CML authentication failed. Check --user / --password.")
        raise typer.Exit(1)
    verify_cml_version(cml)
    return cml


def connect_manager(host: str, port: int, username: str, password: str) -> ManagerClient:
    client = ManagerClient(host, port, username, password)
    try:
        client.login()
    except ManagerAPIError as e:
        log.error("Cannot connect to SD-WAN Manager: %s", e)
        raise typer.Exit(1)
    return client


def basic_configuration_path(ip_type: str) -> Path:
    return MANAGER_CONFIGS_DIR / f"basic_configuration_{ip_type}.tar.gz"


_MANAGER_NOTE_RE = re.compile(r"manager_external_ip\s*=\s*(.+):(\d+)")

_CRYPT64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_SHA512_TRANSPOSE = (
    42, 21,  0,  1, 43, 22, 23,  2, 44, 45, 24,  3,  4, 46, 25, 26,
     5, 47, 48, 27,  6,  7, 49, 28, 29,  8, 50, 51, 30,  9, 10, 52,
    31, 32, 11, 53, 54, 33, 12, 13, 55, 34, 35, 14, 56, 57, 36, 15,
    16, 58, 37, 38, 17, 59, 60, 39, 18, 19, 61, 40, 41, 20, 62, 63,
)


def sha512_crypt(password: str, rounds: int = 5000) -> str:
    pw = password.encode("utf-8")
    salt = "".join(_CRYPT64[b % 64] for b in os.urandom(16)).encode("ascii")
    pw_len, salt_len = len(pw), len(salt)

    def _rep(b: bytes, n: int) -> bytes:
        return (b * (n // len(b) + 1))[:n] if b else b""

    db = hashlib.sha512(pw + salt + pw).digest()

    a = hashlib.sha512(pw + salt)
    a.update(_rep(db, pw_len))
    i = pw_len
    while i:
        a.update(db if i & 1 else pw)
        i >>= 1
    da = a.digest()

    dp = _rep(hashlib.sha512(pw * pw_len).digest(), pw_len)
    ds = hashlib.sha512(salt * (16 + da[0])).digest()[:salt_len]

    dc = da
    for i in range(rounds):
        c = hashlib.sha512(dp if i & 1 else dc)
        if i % 3:
            c.update(ds)
        if i % 7:
            c.update(dp)
        c.update(dc if i & 1 else dp)
        dc = c.digest()

    t = bytes(dc[i] for i in _SHA512_TRANSPOSE)
    out = []
    for k in range(0, 63, 3):
        v = t[k] | (t[k + 1] << 8) | (t[k + 2] << 16)
        out += [_CRYPT64[(v >> s) & 0x3f] for s in (0, 6, 12, 18)]
    out += [_CRYPT64[(t[63] >> s) & 0x3f] for s in (0, 6)]

    prefix = f"$6$rounds={rounds}$" if rounds != 5000 else "$6$"
    return f"{prefix}{salt.decode('ascii')}${''.join(out)}"

@dataclass
class Certs:
    cert: str
    key: str
    chain: str


def load_certs() -> Certs:
    names = {"cert": "signCA.pem", "key": "signCA.key", "chain": "chainCA.pem"}
    loaded: dict[str, str] = {}
    for attr, filename in names.items():
        path = CERTS_DIR / filename
        if not path.exists():
            log.error("Certificate file not found: %s", path)
            raise typer.Exit(1)
        loaded[attr] = path.read_text()
    return Certs(**loaded)


def parse_version(version: str) -> tuple[int, int, int]:
    try:
        major, minor, patch = (int(x) for x in (version.split(".")[:3] + ["0", "0"])[:3])
    except ValueError:
        return 0, 0, 0
    return major, minor, patch


def default_serial_file(manager_version: str) -> Path:
    # The G2 file adds C8000V-G2 (VG2-*) chassis, which only Manager 27.1+ supports
    if parse_version(manager_version) >= (27, 1, 0):
        return G2_SERIAL_FILE
    return G1_SERIAL_FILE


def g1_image_version(version: str) -> str:
    # From 27.1 the plain cat-sdwan-edge-<version> image ID belongs to C8000V-G2
    return f"g1-{version}" if parse_version(version) >= (27, 1, 0) else version


def _normalize_version(version: str) -> str:
    def _pad(seg: str) -> str:
        i = 0
        while i < len(seg) and seg[i].isdigit():
            i += 1
        num, suffix = seg[:i], seg[i:]
        return f"{int(num):02d}{suffix}" if num else seg

    return ".".join(_pad(s) for s in version.split("."))


def resolve_image(cml: ClientLibrary, node_type: str, version: str, hint: str = "") -> str:
    available = [
        img["id"]
        for img in cml.definitions.image_definitions_for_node_definition(node_type)
    ]
    exact = f"{node_type}-{version}"
    if exact in available:
        return exact
    normalized = _normalize_version(version)
    # CML image IDs sometimes use zero-padded segments (26.01.01); accept un-padded input too
    if normalized != version and f"{node_type}-{normalized}" in available:
        return f"{node_type}-{normalized}"
    # CML image IDs sometimes use dashes instead of dots (e.g. 20-18-2-1)
    dash_version = version.replace(".", "-")
    if f"{node_type}-{dash_version}" in available:
        return f"{node_type}-{dash_version}"
    normalized_dash = normalized.replace(".", "-")
    if normalized_dash != dash_version and f"{node_type}-{normalized_dash}" in available:
        return f"{node_type}-{normalized_dash}"
    if node_type in ("cat-sdwan-controller", "cat-sdwan-validator"):
        parts = version.split(".")
        if len(parts) == 4 and parts[-1] == "1":
            fallback_version = ".".join(parts[:-1])
        else:
            parts[-1] = str(int(parts[-1]) - 1)
            fallback_version = ".".join(parts)
        for fv in (fallback_version, fallback_version.replace(".", "-")):
            if f"{node_type}-{fv}" in available:
                log.debug("%s: exact version not found, using %s", node_type, fv)
                return f"{node_type}-{fv}"
    label = node_type.split("-")[2].title()
    versions = [img_id[len(node_type) + 1:] for img_id in available]
    log.error(
        "%s image %s not found in CML. Available: %s.%s",
        label, version, ", ".join(versions) or "none", f" {hint}" if hint else "",
    )
    raise typer.Exit(1)


def sign_device_cert(
    client: ManagerClient,
    certs: Certs,
    device_ip: str,
    *,
    pki: Literal["enterprise", "cisco"] = "enterprise",
) -> None:
    try:
        csr, uuid = client.generate_csr(device_ip)
        if pki == "cisco":
            deadline = time.time() + 300
            while time.time() < deadline:
                for ctrl in client.get_controllers():
                    if ctrl.get("uuid") == uuid and ctrl.get("certInstallStatus") == "Installed":
                        log.info("Certificate installed for %s", device_ip)
                        return
                time.sleep(10)
            raise ManagerAPIError(f"Certificate not installed for {device_ip} within 300s")
        cert = sign_csr(certs.cert, certs.key, csr)
        task_id = client.install_signed_cert(cert)
        client.wait_for_task(task_id)
    except requests.exceptions.RequestException as e:
        raise ManagerAPIError(f"Certificate signing failed for {device_ip}: {e}") from e
    log.info("Certificate installed for %s", device_ip)


def sign_csr(ca_cert_pem: str, ca_key_pem: str, csr_pem: str) -> str:
    ca_cert = x509.load_pem_x509_certificate(ca_cert_pem.encode())
    ca_key: CertificateIssuerPrivateKeyTypes = serialization.load_pem_private_key(  # type: ignore[assignment]
        ca_key_pem.encode(), password=None
    )
    csr = x509.load_pem_x509_csr(csr_pem.encode())
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(ca_cert.subject)
        .public_key(csr.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2 * 365))
        .sign(ca_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def verify_cml_version(cml: ClientLibrary) -> None:
    version = cml.check_controller_version()
    # virl2-client 2.11 supports only the last 3 CML minor versions
    if (version.major, version.minor) < MIN_CML_VERSION:
        log.error("CML %s.%s or later is required (found %s).", *MIN_CML_VERSION, version)
        raise typer.Exit(1)


def detect_ip_type(lab: Lab) -> str:
    ctrl = next(
        (n for n in lab.nodes() if n.node_definition == "cat-sdwan-controller"),
        None,
    )
    if ctrl is None:
        return "v4"
    cfg = ctrl.configuration or ""
    has_v4 = "172.16.0." in cfg
    has_v6 = "fc00:172:16::" in cfg
    if has_v4 and has_v6:
        return "dual"
    if has_v6:
        return "v6"
    return "v4"


def find_lab(cml: ClientLibrary, lab_name: str) -> tuple[Lab, str, int]:
    labs = cml.find_labs_by_title(lab_name)
    if not labs:
        log.error("No lab found with name '%s'.", lab_name)
        raise typer.Exit(1)
    if len(labs) > 1:
        log.error("Multiple labs found with name '%s'. Ensure lab names are unique.", lab_name)
        raise typer.Exit(1)
    lab = labs[0]
    if not lab.notes:
        log.error("Lab '%s' has no notes — was it created by this tool?", lab_name)
        raise typer.Exit(1)
    m = _MANAGER_NOTE_RE.search(lab.notes)
    if not m:
        log.error("Cannot find Manager IP in lab notes — was this lab created by this tool?")
        raise typer.Exit(1)
    return lab, m.group(1), int(m.group(2))


def topology_nodes(topology: dict[str, Any]) -> list[Any]:
    return topology.get("nodes", topology.get("lab", {}).get("nodes", []))


def node_config_text(node: dict[str, Any]) -> str:
    cfg = node.get("configuration", "")
    if isinstance(cfg, list):
        return cfg[0].get("content", "") if cfg else ""
    return cfg or ""


def check_serial_file_match(topology: dict[str, Any], serial_file: Path) -> None:
    nodes = topology_nodes(topology)
    backup_uuids = {
        m.group(1)
        for node in nodes
        if node.get("node_definition") == "cat-sdwan-edge"
        for cfg in [node_config_text(node)]
        if (m := re.search(r"uuid\s*:\s*([\w-]+)", cfg))
    }
    if not backup_uuids:
        return
    try:
        with gzip.open(serial_file, "rb") as gz:
            with tarfile.open(fileobj=gz) as tar:
                member = tar.extractfile("viptela_serial_file")
                if member is None:
                    return
                data = json.loads(member.read())
    except Exception:
        return
    serial_uuids = {d["chassis"] for d in data.get("chassis_list", []) if "chassis" in d}
    missing = backup_uuids - serial_uuids
    if missing:
        log.error(
            "Serial file mismatch: backup edge UUIDs not in serial file: %s. "
            "Restore requires the same serial file used at deploy time.",
            ", ".join(sorted(missing)),
        )
        raise typer.Exit(1)


def wait_for_edges_onboarded(
    client: ManagerClient,
    uuids: list[str],
    *,
    timeout: int = 600,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    pending = set(uuids)
    total = len(uuids)
    deadline = time.time() + timeout
    while pending and time.time() < deadline:
        for v in client.get_vedges():
            uuid = v.get("uuid", "")
            if (
                uuid in pending
                and v.get("certInstallStatus") == "Installed"
                and v.get("reachability") == "reachable"
            ):
                pending.discard(uuid)
                log.info("Edge %s onboarded", uuid)
                if on_progress:
                    on_progress(total - len(pending), total)
        if pending:
            time.sleep(10)
    if pending:
        log.error("Timed out waiting for edges to onboard: %s", ", ".join(sorted(pending)))
        raise typer.Exit(1)

VALIDATOR_FQDN = "validator.sdwan.local"

MANAGER_BOOT_RETRIES = 120
MANAGER_BOOT_INTERVAL = 30


def extract_org_name(path: Path) -> str:
    try:
        with gzip.open(path, "rb") as gz:
            with tarfile.open(fileobj=gz) as tar:
                try:
                    member = tar.extractfile("viptela_serial_file")
                except KeyError:
                    raise ValueError("viptela_serial_file not found in archive")
                if member is None:
                    raise ValueError("viptela_serial_file not found in archive")
                data = json.loads(member.read())
                if "organization" not in data:
                    raise ValueError("organization field missing from serial file")
                return data["organization"]
    except (OSError, gzip.BadGzipFile, tarfile.TarError, json.JSONDecodeError) as e:
        raise ValueError(str(e)) from e


def wait_for_manager(
    manager_ip: str,
    manager_port: int,
    manager_user: str,
    manager_password: str,
    version: str,
    on_status: Callable[[str], None] = lambda _: None,
) -> ManagerClient:
    use_diagnostic = int(version.split(".")[0]) >= 26
    client = ManagerClient(manager_ip, manager_port, manager_user, manager_password)
    for _ in range(MANAGER_BOOT_RETRIES):
        if use_diagnostic:
            boot = _query_boot_diagnostic(manager_ip, manager_port)
            if boot:
                active, total = boot
                on_status(f"SD-WAN Manager booting ({active}/{total} services)...")
        try:
            client.login()
            log.info("SD-WAN Manager login successful")
            return client
        except (ManagerAPIError, requests.exceptions.RequestException):
            pass
        time.sleep(MANAGER_BOOT_INTERVAL)
    log.error("SD-WAN Manager did not become available within 60 minutes.")
    raise typer.Exit(1)


def _query_boot_diagnostic(ip: str, port: int) -> tuple[int, int] | None:
    try:
        response = requests.get(
            f"https://{ip}:{port}/diagnostic/api/v1/boot",
            verify=False,
            timeout=5,
        )
        if response.status_code == 200:
            data = response.json()
            return data["activeServices"], data["totalServices"]
    except Exception:
        pass
    return None


def _cisco_services_registered(services: list[dict[str, Any]]) -> bool:
    return any(s.get("user_id", "—") not in ("—", "", None) for s in services)


def _ensure_cisco_services(
    client: ManagerClient, on_status: Callable[[str], None] | None = None
) -> None:
    if _cisco_services_registered(client.get_cisco_services()):
        log.info("Cisco services already registered")
        return

    try:
        reg = client.initiate_cisco_account_registration()
    except requests.exceptions.RequestException as e:
        raise ManagerAPIError(
            "Cannot reach Cisco cloud services to initiate account registration. "
            "Check that Manager has internet connectivity and try again."
        ) from e
    user_code = reg["user_code"]
    url = reg["verification_uri_complete"]
    expires_in = reg.get("expires_in", 600)

    log.info(
        "ACTION REQUIRED: Open this URL in your browser to register the Cisco account: %s "
        "(expires in %ss)",
        url, expires_in,
    )
    try:
        if webbrowser.open(url):
            log.info("Opened the registration URL in your default browser.")
    except Exception as e:  # pragma: no cover - browser launch is best-effort
        log.debug("Could not auto-open browser: %s", e)
    console.print(
        f"\nCisco account registration required. Open this URL in your browser:\n"
        f"  [bold cyan]{url}[/bold cyan]\n"
    )
    if on_status:
        on_status(f"Waiting for Cisco account registration — open {url}")

    deadline = time.time() + expires_in
    while time.time() < deadline:
        if client.poll_cisco_account_token(user_code):
            break
        time.sleep(5)
    else:
        raise ManagerAPIError("Cisco account registration timed out")

    if on_status:
        on_status("Registering Cisco services...")
    services = client.get_cisco_services()
    if not _cisco_services_registered(services):
        raise ManagerAPIError("Cisco services not available after registration")
    username = services[0]["user_id"]
    try:
        client.register_cisco_services(username)
    except requests.exceptions.RequestException as e:
        raise ManagerAPIError(
            "Cannot reach Cisco cloud services to register services. "
            "Check that Manager has internet connectivity and try again."
        ) from e
    log.info("Cisco services registered for %s", username)


def configure_manager(
    client: ManagerClient,
    version: str,
    org_name: str,
    ca_chain: str,
    *,
    pki: Literal["enterprise", "cisco"] = "enterprise",
    on_status: Callable[[str], None] | None = None,
    proxy_ip: str = "",
    proxy_port: str = "80",
    no_proxy: str = "",
) -> None:
    if client.get_organization() is None:
        client.settings_organization(org_name)
    client.settings_device(VALIDATOR_FQDN)
    client.settings_vedge_cloud("vmanage")
    if proxy_ip:
        client.settings_proxy(proxy_ip, proxy_port, no_proxy)
    if pki == "cisco":
        _ensure_cisco_services(client, on_status)
        client.settings_certificate("cisco", validity_period="1Y", retrieve_interval="1")
    else:
        client.settings_certificate("enterprise")
        client.settings_enterprise_rootca(ca_chain)
    client.settings_data_stream(enable=True, ip_type="systemIp", server_hostname="systemIp", vpn=0)
    client.settings_cloudx("on")
    log.info("SD-WAN Manager settings configured")

    if parse_version(version) >= (20, 18, 1):
        _complete_initial_setup_workflow(client)


def _complete_initial_setup_workflow(client: ManagerClient) -> None:
    existing = client.get_workflows("ux_initial_setup")
    if existing:
        workflow = existing[0]
        if workflow.get("userContext", {}).get("complete"):
            return
        workflow_id = workflow["id"]
    else:
        workflow_id = client.create_workflow(
            "ux_initial_setup",
            {
                "currentStep": 1,
                "complete": False,
                "type": "express",
                "stepsRemaining": 7,
                "version": 1,
                "id": None,
                "navigate": True,
            },
        )
    completed_context: dict[str, Any] = {
        "complete": True,
        "type": "none",
        "currentStep": 0,
        "stepsRemaining": 0,
        "version": 1,
        "id": workflow_id,
        "navigate": True,
    }
    client.update_workflow(workflow_id, "ux_initial_setup", completed_context)
    log.info("Initial setup workflow marked complete")


def collect_control_components(lab: Any) -> list[tuple[str, str]]:
    components: list[tuple[str, str]] = []
    for node in lab.nodes():
        cfg = node.configuration or ""
        if node.node_definition == "cat-sdwan-controller":
            m = re.search(r"<address>((?:172\.16\.0\.1\d+)|(?:fc00:172:16::1\d+))", cfg)
            if m:
                components.append((m.group(1), "vsmart"))
        elif node.node_definition == "cat-sdwan-validator":
            m = re.search(r"<address>((?:172\.16\.0\.2\d+)|(?:fc00:172:16::2\d+))", cfg)
            if m:
                components.append((m.group(1), "vbond"))
    return components


def onboard_control_components(
    client: ManagerClient,
    certs: Certs,
    components: list[tuple[str, str]],
    on_status: Callable[[str], None],
    *,
    pki: Literal["enterprise", "cisco"] = "enterprise",
) -> None:
    total = len(components)
    for i, (ip, personality) in enumerate(components, 1):
        on_status(f"Adding control components ({i}/{total})...")
        try:
            client.add_controller(ip, personality, "admin", "admin")
        except ManagerAPIError as e:
            if "already exists" in str(e):
                log.debug("%s (%s) already exists — skipping", personality, ip)
            else:
                raise

    controllers = client.get_controllers()
    on_status("Signing certificates for control components...")
    pending = [
        d.get("deviceIP", "")
        for d in controllers
        if d.get("serialNumber") == "No certificate installed" and d.get("deviceIP")
    ]
    with ThreadPoolExecutor() as pool:
        futures = [pool.submit(sign_device_cert, client, certs, ip, pki=pki) for ip in pending]
        for f in futures:
            f.result()


def trigger_rediscovery(client: ManagerClient) -> None:
    reachable = [
        {"deviceId": d["uuid"], "deviceIP": d["local-system-ip"]}
        for d in client.get_sync_status()
        if d.get("reachability") == "reachable"
    ]
    if reachable:
        client.rediscover_devices(reachable)
        log.info("Network rediscovery triggered for %d devices", len(reachable))


CONTROLLER_NETWORK_SETTINGS: dict[str, Any] = {
    "dns": {},
    "ntp": {"server": [{"name": "time.google.com", "vpnId": 0, "prefer": False}]},
    "aaa": {
        "authOrder": ["local", "radius", "tacacs"],
        "ciscoTacRoUser": True,
        "ciscoTacRwUser": True,
        "user": [{"name": "admin", "password": "admin"}],
        "accounting": False,
        "adminAuthOrder": False,
        "authFallback": False,
        "logs": {"auditDisable": False, "netconfDisable": False},
    },
    "banner": {"enableFeature": False},
    "logging": {"enableFeature": False},
    "snmp": {"enableFeature": False},
    "controller": {
        "omp": {
            "shutdown": False,
            "filterRoute": {"outbound": {"affinityGroupPreference": False, "tlocColor": False}},
            "outboundPolicyCaching": True,
            "sendBackupPaths": False,
            "discardRejected": False,
            "gracefulRestart": True,
            "timers": {
                "holdTime": 300,
                "advertisementInterval": 1,
                "gracefulRestartTimer": 43200,
                "eorTimer": 300,
            },
        },
        "hubSpokeTopology": False,
    },
    "security": {"protocol": "dtls"},
}


def get_controller_uuids(
    client: ManagerClient, controller_ips: set[str] | None = None
) -> list[str]:
    return [
        d["uuid"]
        for d in client.get_controllers()
        if d.get("personality") == "vsmart"
        and (controller_ips is None or d.get("deviceIP") in controller_ips)
    ]


def configure_controller_network_settings(
    client: ManagerClient, controller_ips: set[str] | None = None
) -> None:
    uuids = get_controller_uuids(client, controller_ips)
    if not uuids:
        log.debug("No controllers to configure — skipping")
        return
    for uuid in uuids:
        client.convert_control_component_to_settings(uuid)
    client.configure_control_component_network_settings(CONTROLLER_NETWORK_SETTINGS)
    task_id = client.deploy_control_component_settings(uuids)
    client.wait_for_task(task_id)
    log.info("Controller network settings deployed to %d controller(s)", len(uuids))


def ensure_cluster_ip_configured(
    client: ManagerClient,
    manager_user: str,
    manager_password: str,
    on_status: Callable[[str], None] = lambda _: None,
    persona: str = "COMPUTE_AND_DATA",
) -> None:
    cluster_list = client.get_cluster_management_list()
    entry = cluster_list[0] if cluster_list else {}
    if entry.get("isIPConfigured"):
        log.info("Cluster IP already configured.")
        return
    if len(entry.get("data", [])) > 1:
        log.info("Multiple vManage nodes present, cluster already set up.")
        return
    system_ip = client.get_local_system_ip()
    cluster_ip = client.get_vpn0_interface_ip(system_ip, "eth2")
    on_status("Configuring cluster IP on primary manager...")
    client.setup_cluster_ip(cluster_ip, persona, manager_user, manager_password)
    log.info("Cluster IP configured: %s — waiting for NMS restart.", cluster_ip)
    on_status("Waiting for Manager to restart after cluster IP setup...")
    time.sleep(120)


def enroll_cluster_manager(
    client: ManagerClient,
    cluster_ip: str,
    persona: str,
    manager_host: str,
    manager_port: int,
    manager_user: str,
    manager_password: str,
    version: str,
    certs: "Certs",
    pki: Literal["enterprise", "cisco"],
    label: str,
    on_status: Callable[[str], None] = lambda _: None,
) -> ManagerClient:
    # cluster IPs are 172.16.254.N and VPN0 IPs are 172.16.0.N
    # — same last octet by deploy convention
    vpn0_ip = "172.16.0." + cluster_ip.split(".")[-1]

    client.add_cluster_node(cluster_ip, persona, manager_user, manager_password)
    client.logout()
    on_status(f"Waiting for Manager to restart after adding {label}...")
    time.sleep(120)
    client = wait_for_manager(manager_host, manager_port, manager_user, manager_password, version)
    on_status(f"Waiting for {label} to be ready in cluster...")

    uuid: str | None = None
    deadline = time.time() + 600
    while time.time() < deadline:
        try:
            entries = client.get_cluster_management_list()
            for n in (entries[0].get("data", []) if entries else []):
                cfg = n.get("configJson", {})
                if cfg.get("deviceIP") == cluster_ip and cfg.get("state", "").lower() == "ready":
                    uuid = cfg.get("uuid")
                    break
            if uuid:
                break
        except ManagerAPIError:
            pass
        time.sleep(10)
    if not uuid:
        raise ManagerAPIError(f"Cluster node {cluster_ip} did not reach Ready state.")

    client.update_device_connection(uuid, vpn0_ip, "admin", manager_password)
    sign_device_cert(client, certs, vpn0_ip, pki=pki)
    log.info("Cluster node %s enrolled and certificate signed.", cluster_ip)
    return client


class _TopologyDumper(yaml.SafeDumper):
    pass


def _literal_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        data = "\n".join(line.rstrip() for line in data.splitlines())
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=None)


_TopologyDumper.add_representer(str, _literal_str)


def dump_topology(topology: Any) -> str:
    return yaml.dump(topology, Dumper=_TopologyDumper, allow_unicode=True, default_flow_style=False)


def run_sastre_task(
    manager_ip: str,
    manager_port: int,
    manager_user: str,
    manager_password: str,
    task: Any,
    task_args: Any,
) -> None:
    from cisco_sdwan.base.rest_api import Rest  # type: ignore[import-untyped]

    with Rest(
        base_url=f"https://{manager_ip}:{manager_port}",
        username=manager_user,
        password=manager_password,
    ) as api:
        output = task.runner(task_args, api)
        if output:
            for entry in output:
                log.debug("Sastre: %s", entry)


@contextmanager
def task_progress(
    console: Console,
    initial: str = "Connecting to CML...",
) -> Iterator[Callable[[str], None]]:
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(initial)

        def update(msg: str) -> None:
            progress.update(task, description=msg)
            log.info(msg)

        yield update


def make_updater(progress: Progress, task: TaskID) -> Callable[[str], None]:
    def update(msg: str) -> None:
        progress.update(task, description=msg)
        log.info(msg)
    return update
