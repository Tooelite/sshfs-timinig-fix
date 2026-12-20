import argparse
import json
from pathlib import Path
import re
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import boot_status as boot
import rollback as rb

TARGET = "/mnt/remote-data"
UNIT = r"mnt-remote\x2ddata.mount"


def event(t, kind, name=UNIT):
    return {"_PID": "1", "UNIT": name, "MESSAGE_ID": kind,
            "__MONOTONIC_TIMESTAMP": str(t)}


class BootTests(unittest.TestCase):
    def test_journal(self):
        net = event(10, boot.OK, boot.NET)
        start = event(20, boot.START)
        end = event(30, boot.OK)
        fail = event(25, boot.FAIL)
        for label, rows, expected in [
            ("clean", [net, start, end], 0),
            ("early", [event(1, boot.START), net, end], 3),
            ("early recovery", [event(1, boot.START), event(2, boot.FAIL), net, start, end], 3),
            ("failure then retry", [net, start, fail, event(27, boot.START), end], 4),
            ("multiple starts", [net, start, end, event(40, boot.START), event(50, boot.OK)], 4),
            ("no data", [], 5),
            ("missing network", [start, end], 5),
            ("missing start", [net, end], 5),
            ("missing result", [net, start], 5),
            ("truncated", [net, event(11, boot.FAIL), start, end], 5),
            ("wrong pid", [net, dict(start, _PID="7"), end], 5),
        ]:
            with self.subTest(label):
                self.assertEqual(boot.classify(UNIT, rows)[0], expected)

    def test_commands(self):
        active = "ActiveState=active\nType=fuse.sshfs\n"
        for props, journal, expected in [
            ("ActiveState=failed", "", 1), ("ActiveState=active\nType=ext4", "", 5),
            (active, "invalid", 5), (active, sp.CalledProcessError(1, "journalctl"), 5),
            (active, "\n".join(map(json.dumps, [event(5, boot.OK, boot.NET),
              event(8, boot.START), event(9, boot.OK)])), 0)
        ]:
            with patch.object(boot.subprocess, "check_output", side_effect=[props, journal]):
                self.assertEqual(boot.main(UNIT)[0], expected)

    def test_invalid_plans(self):
        for args in [("/", ["data.service"]), ("/a/../b", ["data.service"]),
                     (TARGET, ["--bad.service"]), (TARGET, ["x.service"] * 2)]:
            with self.assertRaises(ValueError):
                rb.plan(*args, False)

    def test_usage(self):
        for arg in ([], ["relative"], ["--strict", "/"], ["--strict"]):
            self.assertEqual(sp.run([ROOT/"bin/check-boot.sh", *arg],
                                     capture_output=True).returncode, 2)


class ReferenceTests(unittest.TestCase):
    def test_templates(self):
        readme = (ROOT / "README.md").read_text()
        for block in re.findall(r'\x60{3}bash\n(.*?)\x60{3}', readme, re.S):
            sp.run(["bash", "-n"], input=block, text=True, check=True)
        for name in ("examples/fstab.sshfs", "systemd/90-sshfs-guard.conf",
                     "systemd/80-network-order.conf"):
            self.assertIn((ROOT / name).read_text().split("\n", 1)[1], readme)
        result = sp.check_output(["findmnt", "--fstab", "--tab-file",
            ROOT / "examples/fstab.sshfs", "-rn", "-o", "TARGET,FSTYPE,OPTIONS"], text=True)
        target, kind, options = result.split()
        self.assertEqual((target, kind), (TARGET, "fuse.sshfs"))
        self.assertTrue({"_netdev", "noauto", "nofail"} <= set(options.split(",")))
        self.assertEqual(rb.plan(target, ["example-app.service"], True)[0], UNIT)
        self.assertIn("BindsTo=" + UNIT, readme)
        self.assertIn("After=" + UNIT, readme)

    def test_service_guards(self):
        guard = (ROOT / "systemd/90-sshfs-guard.conf").read_text()
        self.assertIn("ExecCondition=/usr/bin/mountpoint -q " + TARGET, guard)
        for option in ("-f", "-s", "-r"):
            self.assertIn(f"ExecCondition=/usr/bin/test {option} {TARGET}/known-file", guard)
        trigger = (ROOT / "systemd/90-sshfs-retry.conf").read_text()
        self.assertIn("OnFailure=" + rb.RETRY, trigger)
        retry = (ROOT / "systemd" / rb.RETRY).read_text()
        self.assertIn("StartLimitBurst=3", retry)
        self.assertIn("StartLimitIntervalSec=10min", retry)

    def test_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with patch.object(rb, "ROOT", d), patch.object(rb, "FSTAB", d/"fstab"), \
                    patch.object(rb, "ctl") as ctl:
                original = b"# existing\n"
                rb.FSTAB.write_bytes(original)
                svc = ["example-app.service"]
                opts = argparse.Namespace(action="before", directory=d/"backup",
                                          mount=str(d), services=svc, retry=True)
                rb.run(opts)
                paths = rb.plan(str(d), svc, True)[1]
                for path in paths:
                    path.parent.mkdir(exist_ok=True)
                    path.write_text("test")
                opts.mount, opts.services, opts.retry = None, [], False
                opts.action = "record"
                rb.FSTAB.write_text("unrelated change")
                with self.assertRaises(ValueError):
                    rb.run(opts)
                rb.FSTAB.write_bytes(original + f"host:/share {d} fuse.sshfs _netdev 0 0\n".encode())
                clean = rb.FSTAB.read_bytes()
                rb.FSTAB.write_bytes(clean + clean[len(original):])
                with self.assertRaises(ValueError):
                    rb.run(opts)
                rb.FSTAB.write_bytes(clean)
                rb.run(opts)
                opts.action = "preview"
                rb.run(opts)
                opts.action = "apply"
                paths[0].write_text("human edit")
                with self.assertRaises(ValueError):
                    rb.run(opts)
                ctl.assert_not_called()
                paths[0].write_text("test")
                rb.run(opts)
                self.assertEqual(rb.FSTAB.read_bytes(), original)
                self.assertTrue(all(not path.exists() for path in paths))
                ctl.assert_called_with("daemon-reload")
