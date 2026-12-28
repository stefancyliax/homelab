"""Unit tests for NixOS/nodes/canary-node/canary_health.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

NODE_DIR = Path(__file__).resolve().parent
if str(NODE_DIR) not in sys.path:
    sys.path.insert(0, str(NODE_DIR))

import canary_health  # noqa: E402


class TestDetectNeedToReboot(unittest.TestCase):
    def _make_system_tree(
        self,
        root: Path,
        *,
        booted_targets: dict[str, Path],
        current_targets: dict[str, Path],
    ) -> tuple[Path, Path]:
        booted = root / "booted-system"
        current = root / "current-system"
        booted.mkdir()
        current.mkdir()
        for name, target in booted_targets.items():
            (booted / name).symlink_to(target)
        for name, target in current_targets.items():
            (current / name).symlink_to(target)
        return booted, current

    def test_matching_paths_do_not_need_reboot(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            k1 = root / "linux-6.18.1-bzImage"
            i1 = root / "initrd-6.18.1"
            m1 = root / "modules-6.18.1"
            k1.write_text("k1")
            i1.write_text("i1")
            m1.mkdir()

            targets = {"kernel": k1, "initrd": i1, "kernel-modules": m1}
            booted, current = self._make_system_tree(root, booted_targets=targets, current_targets=targets)

            result = canary_health.detect_need_to_reboot(booted, current)
            self.assertFalse(result["needToReboot"])
            self.assertEqual(result["rebootDiffs"], [])
            self.assertEqual(result["bootedKernelPath"], str(k1.resolve()))
            self.assertEqual(result["currentKernelPath"], str(k1.resolve()))

    def test_changed_kernel_triggers_reboot(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            k1 = root / "linux-6.18.1-bzImage"
            k2 = root / "linux-6.18.2-bzImage"
            i1 = root / "initrd-6.18.1"
            m1 = root / "modules-6.18.1"
            k1.write_text("k1")
            k2.write_text("k2")
            i1.write_text("i1")
            m1.mkdir()

            booted, current = self._make_system_tree(
                root,
                booted_targets={"kernel": k1, "initrd": i1, "kernel-modules": m1},
                current_targets={"kernel": k2, "initrd": i1, "kernel-modules": m1},
            )

            result = canary_health.detect_need_to_reboot(booted, current)
            self.assertTrue(result["needToReboot"])
            self.assertEqual(result["rebootDiffs"], ["kernel"])
            self.assertEqual(result["bootedKernelPath"], str(k1.resolve()))
            self.assertEqual(result["currentKernelPath"], str(k2.resolve()))

    def test_changed_initrd_triggers_reboot(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            k1 = root / "linux-6.18.1-bzImage"
            i1 = root / "initrd-1"
            i2 = root / "initrd-2"
            m1 = root / "modules-1"
            k1.write_text("k1")
            i1.write_text("i1")
            i2.write_text("i2")
            m1.mkdir()

            booted, current = self._make_system_tree(
                root,
                booted_targets={"kernel": k1, "initrd": i1, "kernel-modules": m1},
                current_targets={"kernel": k1, "initrd": i2, "kernel-modules": m1},
            )

            result = canary_health.detect_need_to_reboot(booted, current)
            self.assertTrue(result["needToReboot"])
            self.assertEqual(result["rebootDiffs"], ["initrd"])

    def test_missing_dirs_return_false_safely(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = canary_health.detect_need_to_reboot(root / "missing-a", root / "missing-b")
            self.assertFalse(result["needToReboot"])
            self.assertEqual(result["rebootDiffs"], [])


if __name__ == "__main__":
    unittest.main()
