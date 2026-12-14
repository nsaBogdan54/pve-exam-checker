# pve-exam-checker

**English** | [Русский](README.ru.md)

Modular Python tool for automated inspection, unified configuration dumping, and grading of **Proxmox VE** demonstration exam labs (`de2027`, Modules 1–4) across **ALT Linux** and **EcoRouterOS** nodes, complete with a zero-dependency Web UI.

![Web UI Preview](docs/preview2.png)

## Key Features

- **Unified Configuration Collector (`Config` Tab / `collector_all.py`):** Dumps clean configurations across all 7 lab VMs covering Modules 1–4 (network, OSPF/GRE/NAT, DNS/DHCP, RAID/NFS, Samba DC, Ansible, Docker, Nginx/SSL/Basic Auth, Fail2ban, Atop, CUPS, Bacula, ACL, systemd timers, PAM limits, and journald remote upload) without running redundant connectivity probes.
- **Safe Read-Only Inspection:** Does not require `root` access on hypervisor nodes (`PVE1`/`PVE2`).
  - **Linux Nodes (`ALT Linux`):** Inspected via Proxmox API (`qemu-guest-agent`). Standalone checks are executed in-memory via `base64` payloads and built-in `bash /dev/tcp` without pre-copying scripts onto student VMs.
  - **Routers (`EcoRouterOS`):** Temporarily attaches the isolated management interface (`vrf management`, `192.168.255.1/24`) via API per router, retrieves `show running-config` and `show users localdb` over SSH (`paramiko`), and guarantees `link_down=1` restoration in a `try...finally` block.
- **Customizable Exam Variants (`variants_m1/`, `variants_m2/`):** All variable exam parameters (subnet prefixes, usernames, UIDs, SSH/DNAT ports, DB credentials) are isolated into clean Python config files.
- **Built-in Web Interface (`web.py`):** Built purely on Python's standard library (`http.server`). Includes the `Config` overview tab, Module 1 & Module 2 automated graders, in-browser variant editor, quick-jump section bar, sticky section collapse buttons, and raw dump viewer.

## Prerequisites (VM Templates)

- **Linux VMs (`ISP`, `HQ-SRV`, `HQ-CLI`, `BR-FW`, `BR-SRV`):** The `qemu-guest-agent` package **must be installed and enabled** in the base VM templates before deployment (`QEMU Guest Agent` enabled in Proxmox VM Options):
  ```bash
  apt-get update && apt-get install -y qemu-guest-agent
  systemctl enable --now qemu-guest-agent
  ```
- **Checking VM (`chkstset`):** Python 3.9+ with `requests` and `paramiko`, and network access to the Proxmox VE API (`8006/tcp`) and management bridge (`vmbr0`).

## Structure

```text
pve-exam-checker/
├── config.example.py     # Proxmox VE API credentials template
├── web.py                # Zero-dependency Web UI (port 8080)
├── collector_all.py      # Unified Modules 1–4 configuration collector
├── collector_m1.py       # Module 1 state collector
├── check_m1.py           # Module 1 CLI grader
├── variants_m1/          # Module 1 parameter variants (default.py, loader.py)
├── tasks_m1/             # Module 1 parser, check modules, and config evidence extractor
├── collector_m2.py       # Module 2 state collector
├── check_m2.py           # Module 2 CLI grader
├── variants_m2/          # Module 2 parameter variants (default.py, loader.py)
├── tasks_m2/             # Module 2 parser, check modules, and config evidence extractor
├── AGENTS.md             # Architecture & agent integration guide
├── LICENSE               # GNU GPL-3.0
├── README.md             # English documentation
└── README.ru.md          # Russian documentation
```

## Quick Start

### 1. Configuration
```bash
cp config.example.py config.py
chmod 600 config.py
# Edit config.py with your Proxmox VE host, API user, and password
```

Minimum required Proxmox VE privileges for the service account (`ExamChecker@pve`):
- `/vms`: `VM.Audit`, `VM.Monitor`, `VM.Config.Network`
- `/sdn`: `SDN.Use`
- `/pool`: `Pool.Audit`

### 2. CLI Usage
```bash
# Collect unified configuration dump across Modules 1–4
python3 collector_all.py <POOL_NAME>

# Run full inspection & grading for Module 1 or Module 2
python3 check_m1.py <POOL_NAME> --variant default
python3 check_m2.py <POOL_NAME> --variant default

# Re-evaluate an already collected dump offline
python3 check_m1.py <POOL_NAME> --offline
python3 check_m2.py <POOL_NAME> --offline
```

### 3. Web UI
```bash
python3 web.py
# Open http://<CHECKER_VM_IP>:8080 in your browser
```

## Disclaimer

This tool was created solely to automate educational lab assessment and demonstration exam grading in isolated training environments.

## License

Distributed under the **GNU General Public License v3.0 or later** (`GPL-3.0-or-later`). See `LICENSE` for details.
