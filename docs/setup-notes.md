# Lab host setup notes

Host: Windows 11, WSL2 Ubuntu 24.04 (8 vCPU, ~7.6 GB RAM visible to WSL).

## Install

```bash
bash scripts/setup-wsl.sh   # Docker Engine (docker-ce) + Containerlab + python3-venv
```

Then run `wsl --shutdown` from PowerShell so the `docker` group membership applies.

Verified versions:

| Tool | Version |
|---|---|
| Docker Engine | 29.10.1 |
| Containerlab | 0.83.0 |
| Python | 3.12.3 |

Docker Desktop is also installed on the Windows side, but its WSL integration is
left **off** for this distro so it does not conflict with the Docker Engine
installed inside Ubuntu.

## Problem hit: no internet inside WSL

**Symptom:** `apt-get update` failed with `Temporary failure resolving 'archive.ubuntu.com'`.

**Diagnosis:**

| | Subnet | Gateway |
|---|---|---|
| Home Wi-Fi (Windows) | 192.168.0.0/24 | home router 192.168.0.1 |
| WSL NAT network | 192.168.0.0/20 | Windows vEthernet, also 192.168.0.1 |

WSL's NAT subnet overlapped the home LAN, and Windows itself owned 192.168.0.1
on the WSL adapter. Ubuntu could reach 192.168.0.1 (Windows) but nothing beyond
it, so both DNS (to 8.8.8.8) and plain HTTP to public IPs timed out.

**Fix:** switch WSL to mirrored networking in `%USERPROFILE%\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored
dnsTunneling=true
```

followed by `wsl --shutdown`. Ubuntu now shares the Windows Wi-Fi address and
reaches the internet. Containerlab's management network (172.20.20.0/24) is
internal to Docker and is unaffected.
