"""Pure selection tests. No connection to a PLC or physical USB device."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from fieldcall import lan

ROWS = [
    dict(name="LAN", kind=6, usb=False),
    dict(name="USB 1", kind=6, usb=True),
    dict(name="USB 2", kind=6, usb=True),
    dict(name="Wi-Fi", kind=71, usb=False),
]
PLC = "10.77.81.25"
WIFI = ("Wi-Fi", "192.168.3.9", "255.255.255.0")
USB = ("USB 1", "10.1.2.3", "255.255.255.0")


class SelectionTests(unittest.TestCase):
    def test_auto_usb_and_wifi_fallback(self):
        self.assertEqual(lan.preferred(lan.select(ROWS, [WIFI], PLC)).kind, "wifi")
        options = lan.select(ROWS, [WIFI, USB], PLC)
        self.assertEqual(lan.preferred(options).ip, USB[1])
        self.assertEqual(lan.preferred(options, WIFI[1]).ip, WIFI[1])
        self.assertIsNone(lan.preferred(options, "10.0.0.12"))

    def test_mixed_controller_interface_is_excluded(self):
        active = [USB, WIFI, ("USB 1", "10.77.80.8", "255.255.254.0")]
        self.assertEqual([x.ip for x in lan.select(ROWS, active, PLC)], [WIFI[1]])
        with patch.object(lan, "addresses", return_value=active):
            with self.assertRaises(ValueError):
                lan.local_subnet(USB[1], PLC)
            self.assertEqual(lan.local_subnet(WIFI[1], PLC), "192.168.3.0/24")

    def test_non_business_addresses(self):
        ips = [
            ("vEthernet", "10.1.1.1"),
            ("LAN", "192.168.1.12"),
            ("USB 1", "169.254.1.2"),
            ("Wi-Fi", "127.0.0.1"),
            ("USB 2", "203.0.113.8"),
        ]
        self.assertFalse(lan.select(ROWS, [(n, ip, "255.255.255.0") for n, ip in ips], PLC))

    def test_ambiguous_needs_choice(self):
        options = lan.select(ROWS, [USB, ("USB 2", "10.0.1.2", "255.255.255.0")], PLC)
        self.assertIsNone(lan.preferred(options))
        self.assertEqual(lan.preferred(options, USB[1]).ip, USB[1])
