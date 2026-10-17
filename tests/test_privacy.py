"""No personal or network identifiers in the repository.

Two layers. The generic checks run everywhere: MAC addresses, IPv4 addresses,
IPv6 link-local addresses and email addresses, apart from an allowlist of
protocol constants and public examples. The second layer checks a private
denylist of specific identifiers, kept outside the repository (a hashed MAC
is trivially reversed, so it can't live here): the path in
$OMDROP_PRIVATE_IDENTIFIERS, else ~/.config/omdrop-bcm4360/private-identifiers.txt.
Without that file the second layer is skipped.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MAC = re.compile(r"(?<![0-9a-f:])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:])", re.I)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
LINK_LOCAL = re.compile(r"fe80::[0-9a-f:]*[0-9a-f]", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

ALLOWED_MACS = {
    "00:25:00:ff:94:73",  # the AWDL BSSID every AWDL device uses
    "00:00:00:00:00:00",
    "ff:ff:ff:ff:ff:ff",
    "33:33:00:00:00:fb",  # IPv6 mDNS multicast
    "e2:9d:03:6c:58:23",  # omdrop-awdl's own example in send-to-peer
    # Fixtures in the send-to-peer tests taken from omdrop-awdl, public there.
    "aa:50:8e:d9:c9:ce", "7e:49:49:fe:ea:4e", "02:11:22:33:44:55",
    "xx:xx:xx:xx:xx:xx",
}
ALLOWED_IPV4 = {
    "0.0.0.0", "127.0.0.1", "224.0.0.251",
    "6.30.223.271",       # the broadcom-wl version, not an address
}
ALLOWED_LINK_LOCAL = {
    "fe80::e09d:3ff:fe6c:5823",  # omdrop-awdl's example, from the MAC above
    "fe80::1",
}
ALLOWED_EMAILS = {
    "1314883+bxshi@users.noreply.github.com",
    "noreply@anthropic.com",
    "you@example.com",
}
SKIP = {"LICENSE"}


def tracked_files():
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in out.splitlines():
        path = ROOT / name
        if name in SKIP or not path.is_file():
            continue
        try:
            yield name, path.read_text()
        except UnicodeDecodeError:
            yield name, path.read_bytes().decode("latin-1")


def private_identifiers():
    path = Path(os.environ.get("OMDROP_PRIVATE_IDENTIFIERS")
                or Path.home() / ".config/omdrop-bcm4360/private-identifiers.txt")
    if not path.is_file():
        return None
    return [line.strip() for line in path.read_text().splitlines()
            if line.strip() and not line.startswith("#")]


def squash(text):
    """Lower-case, with separators and whitespace removed."""
    return re.sub(r"[\s:.\-]", "", text.lower())


class PrivacyTests(unittest.TestCase):
    def test_no_unexpected_addresses_or_emails(self):
        found = []
        for name, text in tracked_files():
            for rx, allowed in ((MAC, ALLOWED_MACS), (IPV4, ALLOWED_IPV4),
                                (LINK_LOCAL, ALLOWED_LINK_LOCAL), (EMAIL, ALLOWED_EMAILS)):
                for m in rx.finditer(text):
                    if m.group(0).lower() not in allowed:
                        found.append(f"{name}: {m.group(0)}")
        self.assertEqual(found, [])

    def test_no_private_identifiers(self):
        identifiers = private_identifiers()
        if identifiers is None:
            self.skipTest("no private identifier list on this machine")
        found = []
        for name, text in tracked_files():
            flat = squash(text)
            for ident in identifiers:
                needle = squash(ident)
                if len(needle) >= 4 and needle in flat:
                    found.append(f"{name}: {ident}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
