# Catalyst SD-WAN Lab (unreleased)

- Add C8000V-G2 edge support for SD-WAN 27.1+: `images upload` recognizes `c8000vsr-x86_64-universalk9_*_serial.<ver>.qcow2` files, and `add edge`/`add sdrouting` onboard them as `vedge-C8000V-G2` (`vedge-C8000V-G2-SD-ROUTING`)
- The edge generation now follows the uploaded image file, so engineering builds (e.g. `BLD_...`) work without a numeric version; a C8000V-G2 image requires Manager 27.1 or later
- Add `--gen`/`--generation` to `add` (and `generation` to the MCP `add_devices` tool) to pick first-generation C8000V on 27.1+; a value that contradicts the image is an error
- From 27.1, `cat-sdwan-edge-<ver>` is the C8000V-G2 image; first-generation C8000V images of 27.1+ are uploaded as `cat-sdwan-edge-g1-<ver>`, and `images delete` removes both
- `deploy` and `restore` upload `serialFile-g2.viptela` (adds 20 C8000V-G2 serials) for Manager 27.1+ and `serialFile-g1.viptela` otherwise, unless `--serial-file` is given
- `restore` keeps first-generation edges from older backups on the C8000V image when restoring onto 27.1+
- Fix `restore --contr-version`/`--edge-version` writing the version as typed into the topology (e.g. `26.1.1` instead of the image `26.01.01`, or ignoring the controller version fallback), which made the lab import fail
- `restore` now reports a backed-up image missing from CML before importing the lab

# Catalyst SD-WAN Lab 3.2.2 [Dec 3, 2026]

- Update to `virl2-client` 2.11, which moved from `httpx` to `httpx2`; an unreachable CML is reported as `Cannot reach CML` again instead of a raw traceback
- Raise the minimum supported CML version to 2.9 (`virl2-client` 2.11 supports only the last three CML minor versions)
- Show a clear `CML 2.9 or later is required (found <version>)` error on older CML instead of an unhandled `InitializationError`

# Catalyst SD-WAN Lab 3.2.1 [Sep 15, 2026]

- Fix `csdwan-mcp` failing to start on fresh installs with `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` — the MCP server now targets the mcp 2.x SDK, which renamed `FastMCP` to `MCPServer` (the optional extra is now `mcp[cli]>=2.0.0`)
- Fix MCP tools reporting failures without a reason — an unreachable or unauthenticated CML surfaced only as `Task exited with code 1`, and missing `CML_IP`/`CML_USER`/`CML_PASSWORD` as a bare `Error executing tool <name>`
- Fix the MCP server advertising the SDK version instead of the tool version in `serverInfo`

# Catalyst SD-WAN Lab 3.2.0 [Sep 11, 2026]

- Add per-node CPU/RAM overrides to `deploy` via `--manager-cpus`/`--manager-ram`, `--controller-cpus`/`--controller-ram` and `--validator-cpus`/`--validator-ram` (env vars `MANAGER_CPUS`, `MANAGER_RAM`, `CONTROLLER_CPUS`, `CONTROLLER_RAM`, `VALIDATOR_CPUS`, `VALIDATOR_RAM`); each node keeps its image default unless overridden, and overrides are ignored with `--retry`
- Fix `deploy`/`restore` skipping the initial setup workflow completion on Manager 20.18 (was gated to `>= 26`, but the feature was introduced in 20.18.1)
- Fix `deploy` creating two duplicate `admin` users in SD-WAN Manager's cloud-init config when `--manager-user admin` is used (same value as the default account)

# Catalyst SD-WAN Lab 3.1.4 [Jul 28, 2026]

- Fix `restore` crashing with `TypeError: expected string or bytes-like object, got 'list'` when a backed-up edge node was inactive at backup time

# Catalyst SD-WAN Lab 3.1.3 [Jul 23, 2026]

- Fix `restore` failing with `Interface eth2 not found in VPN 0` if modified direct connectivity between SD-WAN Manager eth0 and external connector
- Fix `add` crashing with an unhandled `ReadTimeout` while polling for controller/validator reachability right after boot
- Update `deploy`, `restore` and `add controller` to configure controllers via network-settings instead of attaching a device template (>=20.18)

# Catalyst SD-WAN Lab 3.1.2 [Jul 9, 2026]

- Fix `add` failing with `HTTP 400 Not Defined In Schema Attributes` against config groups (e.g. from an older tool version) that don't define per-device `_mask` variables — device variables are now filtered against the config group's actual schema
- Fix `restore` deleting the Manager node's `admin` account when the configured manager user differs from `admin`
- Fix `restore` creating the cloned manager user without `netadmin`/`global`/`all` group membership, causing `403 Access forbidden` after restore
- Fix `restore` failing to find `topology.yaml` in zip backups that wrap their contents in a single top-level folder
- Fix `restore --directory <relative-path>` failing Sastre restore with `Work directory not found` — backup path is now resolved to absolute before use

# Catalyst SD-WAN Lab 3.1.1 [Jul 1, 2026]

- Fix `backup` task failing to extract config from control-plane nodes (Manager, Controller, Validator) when CML's SSH server rejects public key auth — paramiko now connects with password-only auth (`allow_agent=False, look_for_keys=False`)

# Catalyst SD-WAN Lab 3.1.0 [Jun 30, 2026]

- Fix backup task failing to extract config from SD-WAN and SD-Routing edges when `#` present in interface description
- Add Manager clustering support via `csdwan add managers <version>`
  - Deploys additional Manager nodes into the CML topology with a dedicated Cluster switch
  - Configures cluster IP on the primary Manager and enrolls new nodes one-by-one
  - Supports `--persona` flag (`compute-and-data` default, `compute`, `data`)
  - Certificates signed automatically after each node reaches Ready state (enterprise and Cisco PKI)
- Update `backup` to capture cluster node personas from the live cluster management API and embed them in each Manager's backed-up cloud-init
- Update `restore` to re-enroll secondary Manager nodes into the cluster after Sastre restore
- Refactor progress reporting across all tasks to use a shared `task_progress` context manager and `make_updater` helper; every spinner update now also emits a `log.info` event, making task progress visible to log consumers
- Add optional MCP server (`pip install catalyst-sdwan-lab[mcp]`, entry point `csdwan-mcp`)
  - Exposes all tasks as MCP tools an LLM agent (VS Code Copilot, opencode, …) can drive conversationally
  - Long-running tools (deploy, add_devices, restore, images_upload) run as background jobs and return a `job_id` immediately; agent polls progress via `job_status`

# Catalyst SD-WAN Lab 3.0.1 [Jun 24, 2026]

- Fix issue where `deploy`, `add`, and `restore` tasks fail to find software images when CML image IDs use dashes instead of dots (e.g. `20-18-2-1` instead of `20.18.2.1`)

# Catalyst SD-WAN Lab 3.0.0 [Jun 22, 2026]

Complete rewrite. The tool is now dependency-minimal with no catalystwan SDK, no pyATS, and no pyOpenSSL.

- Drop `catalystwan` SDK — replaced with a thin `requests`-based Manager HTTP client
- Drop `pyats` / `unicon` — replaced with `paramiko` for SSH access to CML nodes
- Drop `pyOpenSSL` — replaced with direct use of `cryptography`
- Migrate packaging from Poetry to `uv`
- Raise minimum Python version to 3.11
- Raise minimum SD-WAN Manager version to 20.15
- Raise minimum CML version to 2.7
- Add `images` subcommand with `list`, `upload`, and `delete` — moves image management out of `setup`
- Add SD-Routing Edge onboarding via config-group-based flow
- Add `--manager-port` option to `deploy` and `restore` for PATty mode (replaces `pat:<port>` syntax)
- Add `--serial-file` option to `deploy` and `restore` for custom `.viptela` serial files and org name
- Add `--output / -o` option to `sign` to write the signed certificate to a file
- Add `--debug` global flag for HTTP-level request/response logging
- Add `--directory` flag to `backup` to save as an unpacked directory instead of a zip archive
- Add support for Catalyst SD-WAN release 26.1.1
- Add progress status for SD-WAN Manager boot in `deploy` and `restore` (Manager >= 26.1.1)
- Skip initial setup workflow on first UI login in `deploy` and `restore` (Manager >= 26.1.1)
- Accept un-padded software versions (`26.1.1` resolved to `26.01.01` automatically)
- Move `setup --list` to `images list` and `setup --delete` to `images delete`
- Rename `--manager` → `--manager-ip`, `--muser` → `--manager-user`, `--mpassword` → `--manager-pass`, `--mmask` → `--manager-mask`, `--mgateway` → `--manager-gateway`, `--ip_type` → `--ip-type`, `--deleteexisting` → `--delete-existing`, `--contr_version` → `--contr-version`, `--edge_version` → `--edge-version`
- Fix issue where SD-Routing devices with version lower than 26.1.1 could fail to be onboarded in add and restore tasks
- Add Cisco PKI support for `deploy` and `restore` (`--pki cisco`, requires Manager 20.18.2+) — device code authentication flow, CSR submission to Cisco cloud, automatic polling for certificate installation
- Add HTTP proxy support for `deploy` and `restore` (`--proxy-ip`, `--proxy-port`, `--no-proxy`) — RFC1918 ranges always excluded from proxy automatically
- Add PKI mode auto-detection to add task — reads current signing mode from Manager, no `--pki` flag needed

# Catalyst SD-WAN Lab 2.1.8 [Mar 5, 2026]

- In setup task, fix issue where --list would fail with `IndexError: list index out of range` when user has invalid image definitions created manually in CML

# Catalyst SD-WAN Lab 2.1.7 [Feb 3, 2026]

- In restore task, add backward compatibility for restoring old backups with legacy disk naming (sdb to vdb conversion for virtio disks)
- In restore task, fix issue where SD-WAN Manager might not boot properly if task is run with SD-WAN Manager username "admin"
- In restore task, fix deprecation warnings by replacing node.config with node.configuration
- In setup task, add verification for IOL and IOL-L2 node definitions
- In setup task, allow to run "csdwan setup --list" without CML administrator privileges

# Catalyst SD-WAN Lab 2.1.6 [Jan 31, 2026]

- Fix issue where backup task creates "sdb" instead of "vdb" in SD-WAN Manager cloud-init
- In deploy task, add additional empty interfaces to SD-WAN Manager that can be used for other use cases like clustering

# Catalyst SD-WAN Lab 2.1.5 [Sep 19, 2025]

- In restore task, fix issue where task might fail if Manager and Controller/Validator versions are not matching
- In restore task, fix issue where the final output contains port 8443 instead of port used by PATty

# Catalyst SD-WAN Lab 2.1.4 [Sep 10, 2025]

- Fix issue where SD-WAN Manager might not boot in CML 2.8 and 2.9

# Catalyst SD-WAN Lab 2.1.3 [Aug 9, 2025]

- In backup task, fix issue where task might fail with generic traceback if SD-WAN Edge uses custom credentials
- In restore task, fix issue where task will fail if PATTy is used and MRF is configured
- In setup task, fix problem where error is not printed on CML-Free
- In setup task, fix problem where refplat ISO images are not converted properly

# Catalyst SD-WAN Lab 2.1.2 [Jul 28, 2025]

- Update minimum versions of aiohttp, cisco-sdwan, urllib3 and virl2-client packages
- Fix issue where DNS resolution for Internet access fails

# Catalyst SD-WAN Lab 2.1.1 [Jun 18, 2025]

- Print error when user tries to use the SD-WAN Lab Tool 2.1.x or higher against CML 2.6.x

# Catalyst SD-WAN Lab 2.1.0 [Jun 17, 2025]

- Drop support for CML 2.6.x
- Add support for IPv6 and dual stack overlays
- Change Gateway node type from c8000v to IOL XE
- Change transports node type from unmanaged_switch to IOL L2 XE
- Update validator cloud-init to support 20.18 release
- Increase SD-WAN Manager CPU count from 8 to 10
- In add task, add option to set custom CPUs and RAM for a device
- In deploy and restore tasks, add check to make sure user is not using default credentials for SD-WAN Manager
- In restore task, add option to change the software version of control components and SD-WAN/SD-Routing edges during restore
- In setup task, add option to delete already defined software images
- In setup task, change behaviour when --list is specified, print software version and exit
- In setup task, verify license and print error that the tool is not supported on CML-Free as it doesn't support required number of nodes
- Fix issue where add task might fail for SD-WAN Manager 20.18 and higher
- Fix issue where add task fails with traceback if user removed default device templates/configuration groups
- Fix issue where restore task fails when --deleteexisting option is used

# Catalyst SD-WAN Lab 2.0.15 [Feb 25, 2025]

- Fixed a problem where the backup task might fail with a "KeyError: 'label'"
- Migrated CLI interface from argparse to click library
- Bump pyats version to 25.1
- Bump minimal python version to 3.9.2 due to https://github.com/pyca/cryptography/pull/12045
- Add support for python 3.13
- Fix a problem where deploy/add/restore tasks might fail with "image_id.split("-")[3] IndexError: list index out of range"
- Enable ip domain-lookup in the basic configuration group

# Catalyst SD-WAN Lab 2.0.14 [Aug 2, 2024]

- Fixed problem where restore task might fail with "IndexError: list index out of range"

# Catalyst SD-WAN Lab 2.0.13 [Jul 5, 2024]

- Added support for SD-WAN Manager 20.15
- In add task, added comment that Validator takes few minutes to build the control connections
- In add task, when requested image version is not available, added print of available images
- In setup task, print warning when image could not be migrated as it is used by some existing labs
- In controller_basic device template, changed default feature profiles to custom one to allow easy change of configuration

# Catalyst SD-WAN Lab 2.0.12 [Jun 18, 2024]

- Added CML PATty support
- In delete task, print lab name when asking user to confirm if lab should be deleted
- In add task, added check to avoid deploying labs with duplicate names (although CML allows labs with duplicate names, this creates confusion for other tasks where lab name is used)

# Catalyst SD-WAN Lab 2.0.11 [May 13, 2024]

- Added sign task

# Catalyst SD-WAN Lab 2.0.10 [May 10, 2024]

- Added support for Python 3.12
- In setup task, added functionality to covert refplat ISO SD-WAN images to proper format so script can use them
- In setup task, added --list parameter to list all SD-WAN software images available on CML server
- Fixed problem where setup task might fail with "Cannot modify read-only node definition"
- Fixed problem where add task could fail with undescriptive error "IndexError: list index out of range"
- Updated README with installation guide for Windows

# Catalyst SD-WAN Lab 2.0.9 [Apr 26, 2024]

#### Fixes:

- Updated release workflow

# Catalyst SD-WAN Lab 2.0.8 [Apr 25, 2024]

#### Fixes:

- Fixed problem where devices connected on SD-WAN Edge Gi3 LAN interface after getting DHCP IP could not connect to the Internet

# Catalyst SD-WAN Lab 2.0.7 [Apr 24, 2024]

#### Fixes:

- Raised minumum Python version to 3.9
- Added support for CML 2.7.0
- Increased gateway router CPU from 1 to 2
- Added support for backup and restore task when SD-WAN Controller/Validator/Edge are custom admin password (same as SD-WAN Manager)

# Catalyst SD-WAN Lab 2.0.6 [Apr 15, 2024]

#### Fixes:

- Updated required packages

#### Optimizations:

- Added automated testing using flake8, isort, black and mypy

# Catalyst SD-WAN Lab 2.0.5 [Mar 28, 2024]

#### New Features:

- Updated license information

# Catalyst SD-WAN Lab 2.0.4 [Mar 24, 2024]

#### New Features:

- Setup tasks now accepts both "viptela-edge..." and "viptela-bond" images for SD-WAN Validator

#### Fixes:

- Fixed problem where setup task with --migrate flag might remove Gateway image
- Fixed problem where config-group creation might fail in 20.14 and higher

# Catalyst SD-WAN Lab 2.0.3 [Mar 18, 2024]

#### Fixes:

- Fixed problem where setup task might fail with TypeError: unsupported operand type(s) for +: 'NoneType' and 'str'

# Catalyst SD-WAN Lab 2.0.2 [Mar 15, 2024]

#### New Features:

- Added Code of Conduct and Security information
- Updated rc-example.sh README.md

# Catalyst SD-WAN Lab 2.0.1 [Mar 12, 2024]

#### New Features:

- License updates
- Added contribution guidelines

# Catalyst SD-WAN Lab 2.0.0 [Mar 9, 2024]

#### New Features:

- Added support for configuration groups in all tasks
- For add task, Edges deployed with software >= 17.12 are using configuration groups by default
- Added support for SD-Routing devices in all tasks
- Added support for backup/restore of Multi-Region Fabric regions and subregions
- Added delete task to remove the lab from CML server
- In restore task, by default the SD-WAN Manager IP, mask, gateway, username and passwords set with script will override these values from backup. This makes it easy to restore on different CML server with different addressing.
- Added --deleteexisting option to restore task for restore task to override the existing lab with same name and vmanage IP
- Added --retry option to deploy and restore task. In case your network connection flaps during task execution, you can add --retry to continue onboarding already booted SD-WAN Manager
- Added --migrate option in setup task to allow smooth migration from SD-WAN Lab 1.x.x to 2.x.x

#### Fixes:

- Fixed a problem where restore of WAN Edge could fail due to logs appearing in the bootstrap configuration
- Fixed a problem where restore was not working when SD-WAN Controllers were attached to custom device template

#### Optimizations:

- Added progress status when running without verbose mode
- Migrated from python-viptela to catalystwan library
- Migrated from setup.py to pyproject.toml
- Aligned with Catalyst SD-WAN naming
- Aligned with Catalyst SD-WAN node definitions from CML
- Changed serial files and org-name to new Virtual Account

#### Removals:

- dropped support for vEdges
- dropped support for SD-WAN releases below 20.4/17.4

# SD-WAN Lab 1.1.4 [Jan 24, 2024]

#### New features:

- Added Internet access on controllers VPN 0 transport and Edges Internet transport
- Added option to specify custom DNS server for Internet access
- Added option to specify custom CML bridge for vManage UI access

# SD-WAN Lab 1.1.3 [Dec 11, 2023]

#### New features:

- For deploy and restore tasks, increased wait time for vManage API to 1 hour and root cert installation timeout to 2 minutes.

#### Fixes:

- Fixed problem where deploy task for 20.9.4.1 vManage and 20.9.4 vSmart/vBond overlay was failing with "Requested software image version 20.9.4.1 is not found in CML."
- Fixed problem where Gateway router was not getting DHCP IP on GigabitEthernet4
- Fixed problem where add task fails with ValueError after user changed vSmart system-ip

# SD-WAN Lab 1.1.2 [Nov 22, 2023]

#### Fixes:

- Fixed problem where add task would fail with ValueError: max() arg is an empty sequence

# SD-WAN Lab 1.1.1 [Nov 21, 2023]

#### New features:

- Increase default numbers of WAN Edge ports from 4 to 8
- Increase number of C8000V available serial numbers from 8 to 20
- Added 10 serial numbers for SD-Routing C8000V
- Added DHCP pool on the LAN interface for C8000V device template

#### Fixes:

- Fixed problem where Internet node was not booting during deploy task
- Fixed problem where backup task fails with: "load()" has been removed
- Fixed problem where cEdge console might stop working after rebooting causing backup task to fail

# SD-WAN Lab 1.1.0 [Sep 13, 2023]

#### New features:

- Introduced support for CML>=2.6, dropped support for CML<2.6
- Implemented new "add" task that automatically onboards additional vSmarts/vBonds/vEdges/cEdges to existing topology
- Added new gateway configuration including VRF split and DHCP pools for INET/MPLS transports and DNS resolution for vBond FQDN
- Added external Internet access for Internet transport with NAT external connector
- Added service VPN 1 and service VPN interface ge0/2 (vEdge) and Gi3 (cEdge) to default device templates that allows to do a quick tests without manually modifying the basic template
- Added automatic enablement of data stream when deploying vManage
- Added support for backup/restore of multiple vSmarts and vBonds
- Added 31 ports on all unmanaged switches in default topology which allows to build larger topologies
- When user requests software image that is not available, tool will print the available software images

#### Fixes:

- Provided final fix for encrypting vManage password in cloud-init
- Fixed problem with 20.12 vManage deployment failure
- Fixed problem where backup was created only for first lab if there were multiple labs with the same name and user was not aware of that
- Fixed problem where backup task was failing when lab contained nodes that doesn't support configuration extract
- Fixed logging to make sure when verbose is enabled, it sets logging level INFO only for sdwan_lab and not for other modules like virl2_client or sastre. This makes easier for people to understand what is happening.

# SD-WAN Lab 1.0.3 [Apr 28, 2023]

#### New features:

- Raised the memory requirements for vmanage (16GB->32GB) and cedge (4GB->5GB) nodes
- Enhanced setup task to be able to update the node definition with new parameters when node is already defined in the CML
- Loosen the packages requirements for the tool

#### Fixes:

- Fixed problem where restore task might fail with "TypeError: expected string or bytes-like object"
- Addressed vulnerability CVE-2022-40897
- Fixed problem where mandatory parameters in backup/restore tasks were treated as optional and were leading to crash

# SD-WAN Lab 1.0.2 [Nov 8, 2022]

#### Fixes:

- Fixed problems with backup and restore tasks

# SD-WAN Lab 1.0.1 [Sep 5, 2022]

#### New features:

- Added AIDE stats collection
- Added support for 20.9 software release

#### Fixes:

- Initial tool release.

# SD-WAN Lab 1.0.0 [Aug 1, 2022]

#### New features:

- Initial tool release.
