"""Compare two supplied PROFINET inventories. No network or device operations."""
import argparse
import ipaddress
import json
import re
import sys


def mac_key(value):
    key = re.sub(r"[-:.]", "", value.strip().lower())
    if not re.fullmatch(r"[0-9a-f]{12}", key) or not int(key, 16) or int(key[:2], 16) & 1:
        raise ValueError("invalid unicast MAC")
    return ":".join(key[i:i + 2] for i in range(0, 12, 2))


def inventory(snapshot):
    devices = {}
    for row in snapshot["devices"]:
        mac = mac_key(row["mac"])
        if mac in devices:
            raise ValueError("duplicate MAC in inventory")
        devices[mac] = (row["id"].strip().lower(), row["name"].strip().lower(),
                        str(ipaddress.IPv4Address(row["ip"])))
    return devices


def compare(data):
    before, after, goal = data["before"], data["after"], data["expected"]
    if not before["interface"].strip() or before["interface"] != after["interface"]:
        raise ValueError("interface mismatch")
    old, new = inventory(before), inventory(after)
    kind = goal["id"].strip().lower()
    name = goal["name"].strip().lower()
    ip = ipaddress.IPv4Address(goal["ip"])
    if not re.fullmatch(r"[0-9a-f]{8}", kind) or not name or ip.is_unspecified or ip.is_multicast:
        raise ValueError("invalid expected identity, name or IP")
    added = sorted(new.keys() - old.keys())
    gone = sorted(old.keys() - new.keys())
    changed = sorted(m for m in old.keys() & new.keys() if old[m] != new[m])
    matches = [m for m in added if new[m][0] == kind]
    conflicts = sorted(m for m, (_, n, a) in new.items() if n == name or a == str(ip))
    report = dict(added=added, missing=gone, changed=changed, matching=matches,
                  name_or_ip_in_use=conflicts, candidate=None)
    if conflicts:
        report["result"] = "check_existing_assignment"
    elif gone or changed:
        report["result"] = "inventory_changed"
    elif len(matches) != 1:
        report["result"] = "ambiguous" if matches else "no_new_match"
    elif new[matches[0]][1:] != ("", "0.0.0.0"):
        report["result"] = "already_configured"
    else:
        report.update(result="candidate_only", candidate=matches[0])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", help="UTF-8 JSON snapshot pair, default stdin")
    args = parser.parse_args()
    try:
        if args.file:
            with open(args.file, encoding="utf-8-sig") as stream:
                data = json.load(stream)
        else:
            data = json.load(sys.stdin)
        print(json.dumps(compare(data), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(str(exc))
