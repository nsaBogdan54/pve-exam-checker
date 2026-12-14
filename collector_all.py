import os
import sys
import time
import re
import subprocess
import requests
import urllib3
import paramiko
from config import PROXMOX_HOST, PVE_USER, PVE_PASS, ROUTER_USER, ROUTER_PASS

urllib3.disable_warnings()
BASE_URL = f"https://{PROXMOX_HOST}:8006/api2/json"
MGMT_LOCAL_IP = "192.168.255.250/24"
MGMT_RTR_IP = "192.168.255.1"
IFACE = "ens18"


def get_pve_session():
    res = requests.post(
        f"{BASE_URL}/access/ticket",
        data={"username": PVE_USER, "password": PVE_PASS},
        verify=False, timeout=5,
    )
    res.raise_for_status()
    data = res.json()["data"]
    return {"PVEAuthCookie": data["ticket"]}, {"CSRFPreventionToken": data["CSRFPreventionToken"]}

def get_pool_vms(pool_name, cookies):
    res = requests.get(f"{BASE_URL}/cluster/resources?type=vm", cookies=cookies, verify=False, timeout=5).json()
    vms = [
        v for v in res.get("data", [])
        if v.get("type") == "qemu"
        and v.get("pool") == pool_name
        and "chkstset" not in v.get("name", "").lower()
        and "checkstud" not in v.get("name", "").lower()
    ]
    return sorted(vms, key=lambda x: x.get("vmid", 0))


def run_linux_cmd(node, vmid, cmd, cookies, csrf):
    r_exec = requests.post(
        f"{BASE_URL}/nodes/{node}/qemu/{vmid}/agent/exec",
        cookies=cookies, headers=csrf,
        json={"command": ["sh", "-c", cmd]},
        verify=False, timeout=5,
    )
    if r_exec.status_code != 200:
        return f"[OHSHIBKA_200 {r_exec.status_code}]: {r_exec.text.strip()}"
    pid = r_exec.json()["data"]["pid"]
    for _ in range(120):
        time.sleep(0.3)
        st = requests.get(
            f"{BASE_URL}/nodes/{node}/qemu/{vmid}/agent/exec-status",
            cookies=cookies, params={"pid": pid},
            verify=False, timeout=5,
        ).json().get("data", {})
        if st.get("exited") == 1:
            out = (st.get("out-data") or "").strip()
            err = (st.get("err-data") or "").strip()
            return out if out else err
    return "[AGENT_TIMEOUT]"

def set_net0_link(node, vmid, link_up, cookies, csrf):
    cfg_url = f"{BASE_URL}/nodes/{node}/qemu/{vmid}/config"
    cfg = requests.get(cfg_url, cookies=cookies, verify=False, timeout=5).json().get("data", {})
    net0 = cfg.get("net0", "")
    if not net0:
        raise RuntimeError("net0 not found")
    clean_net0 = re.sub(r",?link_down=\d+", "", net0)
    new_net0 = clean_net0 if link_up else f"{clean_net0},link_down=1"
    res = requests.post(cfg_url, cookies=cookies, headers=csrf, data={"net0": new_net0}, verify=False, timeout=5)
    res.raise_for_status()


def wait_for_ping(ip, max_wait=15):
    subprocess.run(["ip", "neigh", "del", ip, "dev", IFACE], stderr=subprocess.DEVNULL)
    start = time.time()
    while time.time() - start < max_wait:
        res = subprocess.run(["ping", "-c", "1", "-W", "1", ip], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode == 0:
            return True
        time.sleep(0.3)
    return False

def fetch_ecorouter_config(node, vmid, cookies, csrf):
    try:
        set_net0_link(node, vmid, link_up=True, cookies=cookies, csrf=csrf)
        if not wait_for_ping(MGMT_RTR_IP, max_wait=15):
            return "[ERROR]: router ping failed"
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(MGMT_RTR_IP, username=ROUTER_USER, password=ROUTER_PASS, timeout=5, look_for_keys=False, allow_agent=False)
            chan = client.invoke_shell()
            for cmd in ("", "enable\n", "terminal length 0\n"):
                if cmd:
                    chan.send(cmd)
                time.sleep(0.5)
                if chan.recv_ready():
                    chan.recv(4096)
            chan.send("show running-config\n")
            time.sleep(1.2)
            out = ""
            while chan.recv_ready():
                out += chan.recv(16384).decode("utf-8", errors="ignore")
                time.sleep(0.1)
            chan.send("show users localdb\n")
            time.sleep(0.8)
            users_out = ""
            while chan.recv_ready():
                users_out += chan.recv(8192).decode("utf-8", errors="ignore")
                time.sleep(0.1)
            client.close()
            out = out.replace("\r\n", "\n").replace("\r", "")
            start_idx = out.find("!")
            run_cfg = out[start_idx:] if start_idx != -1 else out
            return f"=== RUNNING-CONFIG ===\n{run_cfg.strip()}\n\n=== USERS LOCALDB ===\n{users_out.replace(chr(13), '').strip()}"
        except Exception as e:
            client.close()
            return f"[SSH_ERROR]: {e}"
    finally:
        try:
            set_net0_link(node, vmid, link_up=False, cookies=cookies, csrf=csrf)
        except Exception as e:
            print(f"\n[CRITICAL] link_down failed ({vmid}): {e}")

def build_all_cmd(vm_name):
    n = vm_name.upper()
    parts = [
        "echo '=== NETWORK, SYSTEM & USERS (M1) ===' && echo 'HOSTNAME:' $(hostnamectl --static 2>/dev/null || hostname) && echo 'TIMEZONE:' $(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null) && echo 'IP_FORWARD:' $(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null) && ip -br a && echo '--- ROUTES ---' && ip route",
        "echo '=== SSH & SUDO (M1) ===' && B=$(sshd -T 2>/dev/null | grep -E '^(port|allowusers|maxauthtries|banner|permitrootlogin) '); echo \"$B\"; BF=$(echo \"$B\" | awk '/^banner /{print $2}'); echo '--- BANNER ---'; [ -n \"$BF\" ] && [ \"$BF\" != 'none' ] && [ -f \"$BF\" ] && head -n 10 \"$BF\" || true; echo '--- USERS & SUDO ---'; (grep -E '2027|sshuser|auditor' /etc/passwd 2>/dev/null || true); (grep -hvE '^#|^$' /etc/sudoers.d/* 2>/dev/null || true)",
    ]
    if "ISP" in n:
        parts.append("echo '=== NAT, CHRONY & NGINX (M1-M3) ===' && (iptables-save 2>/dev/null; nft list ruleset 2>/dev/null || true) && echo '--- CHRONY ---' && (grep -vE '^#|^$' /etc/chrony.conf 2>/dev/null || true) && echo '--- NGINX ---' && (grep -rnE 'server_name|proxy_pass|auth_basic|ssl_certificate|listen' /etc/nginx/ 2>/dev/null || true) && echo '--- HTPASSWD ---' && (cat /etc/nginx/.htpasswd /etc/nginx/*htpasswd* 2>/dev/null || true) && echo '--- SSL CERTS ---' && (find /etc/nginx -maxdepth 3 \\( -name '*.cer' -o -name '*.crt' \\) -exec sh -c 'echo FILE: $1 && openssl x509 -in $1 -noout -subject -issuer -dates' _ {} \\; 2>/dev/null || true)")
    if "BR-FW" in n:
        parts.append("echo '=== FRR OSPF & NAT (M1) ===' && (vtysh -c 'show running-config' 2>/dev/null || cat /etc/frr/frr.conf 2>/dev/null || true) && echo '--- NAT ---' && (iptables-save 2>/dev/null; nft list ruleset 2>/dev/null || true)")
    if "HQ-SRV" in n:
        parts.append("echo '=== DHCP & DNS (M1) ===' && (grep -rhvE '^#|^$' /etc/dhcp/* /etc/kea/* /etc/dnsmasq* /etc/bind/* 2>/dev/null | head -n 120 || true)")
        parts.append("echo '=== RAID, NFS & WEB (M2) ===' && (cat /proc/mdstat 2>/dev/null; grep -E 'md|nfs|raid' /etc/fstab /etc/exports 2>/dev/null || true) && echo '--- APACHE ---' && (grep -rhvE '^#|^$' /etc/httpd2/conf/sites-enabled.d/* /etc/apache2/sites-enabled/* 2>/dev/null | head -n 40 || true)")
        parts.append("echo '=== GOST, ATOP, CUPS, FAIL2BAN & BACKUP (M3) ===' && echo 'GOST:' $(control openssl-gost 2>/dev/null || true) && (find /root /etc/bacula /etc/ssl -maxdepth 2 \\( -name '*.cer' -o -name '*.crt' \\) -exec sh -c 'echo CERT: $1 && openssl x509 -in $1 -noout -subject -dates' _ {} \\; 2>/dev/null || true) && echo '--- ATOP ---' && (grep -rnE '600|420|INTERVAL' /lib/systemd/system/atop* /etc/systemd/system/atop* /etc/sysconfig/atop /etc/default/atop 2>/dev/null || true) && echo '--- CUPS ---' && (lpstat -p -d 2>/dev/null || true) && echo '--- FAIL2BAN ---' && (cat /etc/fail2ban/jail.local /etc/fail2ban/jail.d/* 2>/dev/null; fail2ban-client status sshd 2>/dev/null || true) && echo '--- BACKUP ---' && (cat /etc/bacula/bacula-dir.conf /etc/bacula/bconsole.conf 2>/dev/null; systemctl list-units --type=service | grep -iE 'bacula|cyber|acronis' 2>/dev/null || true)")
        parts.append("echo '=== ACL, TIMER, LIMITS & JOURNAL (M4) ===' && (getfacl /opt/audit_data 2>/dev/null; id auditor1 2>/dev/null || true) && echo '--- SCRIPTS & TIMERS ---' && (head -n 40 /usr/local/bin/*.sh /etc/systemd/system/*.service /etc/systemd/system/*.timer 2>/dev/null; systemctl list-timers --all 2>/dev/null || true) && echo '--- LIMITS ---' && (grep -rhvE '^#|^$' /etc/security/limits.conf /etc/security/limits.d/* 2>/dev/null; su - auditor1 -c 'ulimit -Sn && ulimit -Hn' 2>/dev/null || true) && echo '--- JOURNAL REMOTE ---' && (cat /etc/systemd/journal-remote.conf /etc/systemd/journal-remote.conf.d/* /etc/systemd/system/systemd-journal-remote.service.d/* 2>/dev/null; ls -lh /var/log/remote_journals/ 2>/dev/null || true)")
    if "HQ-CLI" in n:
        parts.append("echo '=== DOMAIN, NFS & BROWSER (M2) ===' && (realm list 2>/dev/null || wbinfo -t 2>/dev/null || true) && (grep -E 'nfs|cifs' /etc/fstab /etc/auto* 2>/dev/null || true) && echo 'BROWSER:' $(rpm -qa | grep -i yandex-browser | tr '\\n' ' ')")
        parts.append("echo '=== CERTS, CUPS, BACKUP & JOURNAL (M3-M4) ===' && (ls -la /etc/pki/ca-trust/source/anchors/ 2>/dev/null || true) && echo '--- CUPS ---' && (lpstat -p -d 2>/dev/null || true) && echo '--- BACKUP ---' && (cat /etc/bacula/bacula-sd.conf 2>/dev/null; ls -lh /backup 2>/dev/null || true) && echo '--- JOURNAL UPLOAD ---' && (cat /etc/systemd/journal-upload.conf /etc/systemd/journal-upload.conf.d/* 2>/dev/null; systemctl is-active systemd-journal-upload 2>/dev/null || true)")
    if "BR-SRV" in n:
        parts.append("echo '=== SAMBA DC, DNS & USERS (M2-M3) ===' && (samba-tool domain passwordsettings show 2>/dev/null || true) && echo 'USERS:' $(samba-tool user list 2>/dev/null | tr '\\n' ' ') && echo 'DNS:' $(samba-tool dns query 127.0.0.1 au-team.irpo @ ALL -U Administrator%P@ssw0rd 2>/dev/null | tr '\\n' ' ' || true)")
        parts.append("echo '=== ANSIBLE & DOCKER (M2-M3) ===' && (find /etc/ansible -maxdepth 2 -type f ! -name '*~' ! -name '*-' -exec head -n 60 {} + 2>/dev/null || true) && echo '--- INVENTORY LIST ---' && (cd /etc/ansible 2>/dev/null && ansible-inventory --list 2>/dev/null || true) && echo '--- PC-INFO ---' && (head -n 30 /etc/ansible/PC-INFO/* 2>/dev/null || true) && echo '--- DOCKER ---' && (docker ps -a --format '{{.Names}} | {{.Image}} | {{.Ports}} | {{.Status}}' 2>/dev/null || true)")
    return " && ".join(parts)

def main():
    if len(sys.argv) < 2:
        sys.exit(1)
    pool_name = sys.argv[1].strip()
    cookies, csrf = get_pve_session()
    vms = get_pool_vms(pool_name, cookies)
    if not vms:
        sys.exit(1)
    report_lines = ["=" * 70, f"CONFIG DUMP (M1-M4): {pool_name}", "=" * 70]
    try:
        subprocess.run(["ip", "addr", "replace", MGMT_LOCAL_IP, "dev", IFACE], check=True)
        for vm in vms:
            name, vmid, node, status = vm.get("name", ""), vm.get("vmid"), vm.get("node"), vm.get("status")
            report_lines.append(f"\n{'#' * 70}\nМАШИНА: {name} | VMID: {vmid} | НОДА: {node} | СТАТУС: {status}\n{'#' * 70}")
            if status != "running":
                report_lines.append("[SKIP] VM off")
                continue
            if "rtr" in name.lower():
                report_lines.append(fetch_ecorouter_config(node, vmid, cookies, csrf))
            else:
                report_lines.append(run_linux_cmd(node, vmid, build_all_cmd(name), cookies, csrf))
    finally:
        subprocess.run(["ip", "addr", "del", MGMT_LOCAL_IP, "dev", IFACE], stderr=subprocess.DEVNULL)
    pool_dir = os.path.join("dumps", pool_name)
    os.makedirs(pool_dir, exist_ok=True)
    out_file = os.path.join(pool_dir, f"config_{pool_name}.txt")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write("\n".join(report_lines))
    print(f"[DONE] Saved to: {out_file}")

if __name__ == "__main__":
    main()
