import logging
import re
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.progress import (
    BarColumn,
    FileSizeColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TransferSpeedColumn,
)
from rich.table import Table
from virl2_client.exceptions import APIError

from catalyst_sdwan_lab.cml_client import upload_image_file

from .utils import (
    SDWAN_ALL_NODE_DEFS,
    connect_cml,
    console,
    g1_image_version,
    make_updater,
    parse_version,
    task_progress,
)

log = logging.getLogger(__name__)

_VIPTELA_TYPE_MAP = {
    "vmanage": "cat-sdwan-manager",
    "smart": "cat-sdwan-controller",
    "edge": "cat-sdwan-validator",
    "bond": "cat-sdwan-validator",
}

_VIPTELA_RE = re.compile(r"viptela-(vmanage|smart|edge|bond)-([\d.]+)-")
_C8000V_RE = re.compile(r"c8000vsr-x86_64-universalk9_\d+G_serial\.([\w.]+)\.qcow2$")
_C8000V_G1_RE = re.compile(r"c8000v-universalk9_\d+G_serial\.([\w.]+)\.qcow2$")


def _normalize_id(image_id: str) -> str:
    # CML stores image IDs with dashes (e.g. cat-sdwan-manager-20-13-1); normalize to dots.
    for node_type in SDWAN_ALL_NODE_DEFS:
        prefix = f"{node_type}-"
        if image_id.startswith(prefix):
            version = image_id[len(prefix):]
            g1, version = ("g1-", version[3:]) if version.startswith("g1-") else ("", version)
            return f"{node_type}-{g1}{version.replace('-', '.')}"
    return image_id


def _parse_filename(filename: str) -> tuple[str, str] | None:
    m = _VIPTELA_RE.match(filename)
    if m:
        return _VIPTELA_TYPE_MAP[m.group(1)], m.group(2)
    m = _C8000V_RE.match(filename)
    if m:
        if parse_version(m.group(1)) < (27, 1, 0):
            log.warning("Skipping %s: C8000V-G2 images require version 27.1 or later", filename)
            return None
        return "cat-sdwan-edge", m.group(1)
    m = _C8000V_G1_RE.match(filename)
    if m:
        return "cat-sdwan-edge", g1_image_version(m.group(1))
    return None


def upload(cml_host: str, cml_user: str, cml_password: str, images_dir: Path) -> None:
    candidates: list[tuple[Path, str, str]] = []
    for path in sorted(images_dir.glob("*.qcow2")):
        parsed = _parse_filename(path.name)
        if parsed is not None:
            node_type, version = parsed
            candidates.append((path, node_type, version))

    if not candidates:
        log.warning("No SD-WAN image files found in %s", images_dir)
        return

    log.info("Found %d candidate image file(s) in %s", len(candidates), images_dir)
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        FileSizeColumn(),
        TransferSpeedColumn(),
        TaskProgressColumn(),
        console=console,
        transient=True,
    ) as progress:
        status = progress.add_task("Connecting to CML...")
        update = make_updater(progress, status)
        cml = connect_cml(cml_host, cml_user, cml_password)
        try:
            update("Checking existing images...")
            existing = {_normalize_id(img["id"]) for img in cml.definitions.image_definitions()}
            progress.remove_task(status)

            node_defs: dict[str, Any] | None = None
            for path, node_type, version in candidates:
                norm_id = f"{node_type}-{version}"
                if norm_id in existing:
                    log.info("Skipping %s (already exists)", norm_id)
                    console.print(f"  [dim]SKIPPED[/dim]  {norm_id} (already exists)")
                else:
                    if node_defs is None:
                        node_defs = {nd["id"]: nd for nd in cml.definitions.node_definitions()}
                    if node_type not in node_defs:
                        log.error("Node definition '%s' not found. Run 'setup' first.", node_type)
                        raise typer.Exit(1)
                    log.info("Starting upload of %s (%s)...", norm_id, path.name)
                    task = progress.add_task(f"Uploading {path.name}", total=path.stat().st_size)
                    upload_image_file(
                        cml._session,
                        path,
                        on_progress=lambda sent, _, t=task: progress.update(t, completed=sent),
                    )
                    progress.remove_task(task)
                    label = f"{node_defs[node_type]['ui']['label']} {version}"
                    cml.definitions.upload_image_definition({
                        "id": norm_id,
                        "node_definition_id": node_type,
                        "label": label,
                        "disk_image": path.name,
                    })
                    log.info("Uploaded %s", norm_id)
                    console.print(f"  [green]UPLOADED[/green] {norm_id}")
        finally:
            cml.logout()
    console.print("[green]Upload complete.[/green]")


def list_versions(cml_host: str, cml_user: str, cml_password: str) -> None:
    with task_progress(console) as update:
        cml = connect_cml(cml_host, cml_user, cml_password)
        try:
            update("Fetching image definitions...")
            all_images = cml.definitions.image_definitions()
            table = Table(title="Catalyst SD-WAN Software Versions")
            table.add_column("Node Type", style="cyan")
            table.add_column("Versions")
            for node_type in SDWAN_ALL_NODE_DEFS:
                versions = [
                    _normalize_id(img["id"])[len(node_type) + 1:]
                    for img in all_images
                    if img.get("node_definition_id") == node_type
                ]
                table.add_row(node_type, ", ".join(versions) if versions else "[dim]none[/dim]")
        finally:
            cml.logout()
    console.print(table)


def delete(
    cml_host: str, cml_user: str, cml_password: str, versions: list[str], dry_run: bool = False
) -> None:
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
        transient=True,
    ) as progress:
        status = progress.add_task("Connecting to CML...")
        update = make_updater(progress, status)
        cml = connect_cml(cml_host, cml_user, cml_password)
        try:
            update("Checking image definitions...")
            image_map = {
                _normalize_id(img["id"]): img
                for img in cml.definitions.image_definitions()
            }
            ids = [f"{nt}-{v}" for v in versions for nt in SDWAN_ALL_NODE_DEFS]
            ids += [f"cat-sdwan-edge-g1-{v}" for v in versions]
            to_delete = [(i, image_map[i]) for i in ids if i in image_map]
            progress.remove_task(status)

            if not to_delete:
                log.warning("No matching image definitions found.")
                return

            log.info("Deleting %d image definition(s)", len(to_delete))
            files_to_delete: list[str] = []
            task = progress.add_task("Deleting images", total=len(to_delete))
            for norm_id, img in to_delete:
                progress.update(task, description=f"Deleting {norm_id}")
                if dry_run:
                    console.print(f"  [dim]DRY RUN[/dim]  {norm_id} ({img['disk_image']})")
                else:
                    if img.get("read_only"):
                        cml.definitions.set_image_definition_read_only(img["id"], False)
                    try:
                        cml.definitions.remove_image_definition(img["id"])
                        files_to_delete.append(img["disk_image"])
                        console.print(f"  [green]DELETED[/green]  {norm_id}")
                    except APIError as e:
                        console.print(f"  [red]FAILED[/red]   {norm_id}: {escape(str(e))}")
                progress.advance(task)

            for filename in files_to_delete:
                cml.definitions.remove_dropfolder_image(filename)
                console.print(f"  [green]DELETED FILE[/green] {filename}")
        finally:
            cml.logout()
    if dry_run:
        console.print("[dim]Dry run — nothing was deleted.[/dim]")
    else:
        console.print("[green]Delete complete.[/green]")
