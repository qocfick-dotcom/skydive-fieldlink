"""Business network selection. No device discovery or network settings changes."""

import ipaddress
import json
import os
import re
import socket
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

import psutil

PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# Report only adapter type, friendly name and bus, not hardware identifiers.
QUERY = r"""
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference='Stop'
@(Get-NetAdapter -Physical | ForEach-Object {
    [pscustomobject]@{
        name=$_.Name
        kind=[int]$_.InterfaceType
        medium=[int]$_.NdisPhysicalMedium
        usb=($_.PnPDeviceID -like 'USB\*')
    }
}) | ConvertTo-Json -Compress
"""


@dataclass(frozen=True)
class Adapter:
    name: str
    kind: str
    ip: str
    network: str

    def info(self):
        return asdict(self)


def physical():
    if os.name == "nt":
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            raw = subprocess.run(
                [str(exe), "-NoProfile", "-NonInteractive", "-Command", QUERY],
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                check=True,
                timeout=9,
            )
            rows = json.loads(raw.stdout or b"[]")
            return [rows] if isinstance(rows, dict) else rows or []
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    # No guess from "USB" in a vendor label. Only a clear WLAN alias is eligible.
    return [
        {"name": name, "kind": 71}
        for name in psutil.net_if_addrs()
        if re.fullmatch(r"(WLAN|Wi-Fi|无线局域网)( \d+)?", name, re.I)
    ]


def addresses():
    up = psutil.net_if_stats()
    return sorted(
        (name, a.address, a.netmask)
        for name, rows in psutil.net_if_addrs().items()
        if name in up and up[name].isup
        for a in rows
        if a.family == socket.AF_INET and a.netmask
    )


def select(rows, active, plc):
    target = ipaddress.ip_address(plc) if plc else None
    out = []
    for row in rows:
        if row.get("kind") == 71 or row.get("medium") in (1, 9):
            kind = "wifi"
        elif row.get("kind") == 6 and row.get("usb"):
            kind = "usb"
        else:
            continue
        name = row["name"]
        nets = [ipaddress.ip_interface(f"{ip}/{mask}") for nic, ip, mask in active if nic == name]
        if target and any(target in nic.network for nic in nets):
            continue
        for nic in nets:
            if not any(nic.network.subnet_of(net) for net in PRIVATE):
                continue
            if nic.ip in (nic.network.network_address, nic.network.broadcast_address):
                continue
            out.append(Adapter(name, kind, str(nic.ip), str(nic.network)))
    return sorted(out, key=lambda x: (x.kind != "usb", x.name, x.ip))


def discover(plc):
    return select(physical(), addresses(), plc)


def preferred(options, selected=""):
    if selected:
        return next((x for x in options if x.ip == selected), None)
    for kind in ("usb", "wifi"):
        available = [x for x in options if x.kind == kind]
        if len(available) == 1:
            return available[0]
    return None


def local_subnet(address, plc):
    if ipaddress.ip_address(address).is_loopback:
        return "127.0.0.0/8"
    active = addresses()
    for name, ip, mask in active:
        if ip != address:
            continue
        networks = [ipaddress.ip_network(f"{a}/{m}", strict=False) for n, a, m in active if name == n]
        if plc and any(ipaddress.ip_address(plc) in net for net in networks):
            raise ValueError("该网卡包含 PLC 网段，请另选业务网卡。")
        net = ipaddress.ip_network(f"{ip}/{mask}", strict=False)
        if not any(net.subnet_of(n) for n in PRIVATE):
            break
        return str(net)
    raise ValueError("未找到可用的局域网 IPv4 地址。")
