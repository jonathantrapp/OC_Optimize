"""GPU capability classification: only the exact validated target may write."""

import unittest

from oc_optimize.devices import READ_ONLY, RTX_3070_FE, UNSUPPORTED, VALIDATED, architecture_of, chip_code, classify
from oc_optimize.hardware import verify_target
from oc_optimize.model import ScanError


def info(**changes):
    base = {
        "name": "NVIDIA GeForce RTX 3070", "codename": "GA104", "arch": {"arch": {"GA100": "GA104"}},
        "ram_type": "GDDR6", "ram_maker": "Samsung", "physical_frame_buffer": 8388608, "driver_version": "617.42",
        "bus": {"bus": {"PciExpress": {"ids": {"device_id": RTX_3070_FE.device_id,
                                               "subsystem_id": RTX_3070_FE.subsystem_id}}}},
    }
    base.update(changes)
    return base


def ids(device, subsystem):
    return {"bus": {"bus": {"PciExpress": {"ids": {"device_id": device, "subsystem_id": subsystem}}}}}


class ClassificationTests(unittest.TestCase):
    def test_exact_target_is_validated(self):
        cap = classify(info())
        self.assertEqual(cap.level, VALIDATED)
        self.assertTrue(cap.writes_allowed)
        self.assertEqual(cap.semantics, "ga104-617.42")
        self.assertEqual(cap.architecture, "Ampere")
        self.assertEqual(cap.vram_mib, 8192)
        self.assertEqual(cap.envelope["board_w"], 220)

    def test_other_driver_is_read_only_unless_operator_names_it(self):
        self.assertEqual(classify(info(driver_version="621.01")).level, READ_ONLY)
        cap = classify(info(driver_version="621.01"), driver_version="621.01")
        self.assertEqual(cap.level, VALIDATED)
        self.assertTrue(any("measured on driver 617.42" in w for w in cap.warnings))

    def test_same_chip_on_a_partner_board_is_read_only(self):
        cap = classify(info(**ids(RTX_3070_FE.device_id, 0x39071462)))
        self.assertEqual(cap.level, READ_ONLY)
        self.assertFalse(cap.writes_allowed)
        self.assertTrue(any("not a validated target" in r for r in cap.reasons))

    def test_other_memory_vendor_is_read_only(self):
        self.assertEqual(classify(info(ram_maker="Hynix")).level, READ_ONLY)

    def test_other_architectures_are_read_only_with_reasons(self):
        for chip, family, device, arch_name in (("GA102", "GA100", 0x220610DE, "Ampere"),
                                                ("AD104", "AD100", 0x278610DE, "Ada Lovelace"),
                                                ("TU104", "TU100", 0x1E8710DE, "Turing"),
                                                ("GB203", "GB200", 0x2C0510DE, "Blackwell")):
            cap = classify(info(name=f"NVIDIA {chip}", codename=chip, arch={"arch": {family: chip}},
                                **ids(device, 0x12345678)), {"power_limit_w": 285.0})
            self.assertEqual(cap.level, READ_ONLY, chip)
            self.assertEqual(cap.architecture, arch_name)
            self.assertFalse(cap.writes_allowed)
            self.assertEqual(cap.envelope, {"board_w": 285.0})
        self.assertTrue(any("unmeasured" in r for r in classify(
            info(codename="AD104", arch={"arch": {"AD100": "AD104"}}, **ids(0x278610DE, 1))).reasons))

    def test_non_nvidia_or_unknown_is_unsupported(self):
        self.assertEqual(classify(info(**ids(0x73BF1002, 0))).level, UNSUPPORTED)
        self.assertEqual(classify(info(arch={"arch": {"XX100": "ZZ999"}}, codename="ZZ999")).level, UNSUPPORTED)
        self.assertEqual(classify(None).level, UNSUPPORTED)
        self.assertEqual(classify("garbage").level, UNSUPPORTED)

    def test_target_match_needs_the_architecture_readback(self):
        # The codename alone identifies the chip for display, never for writes.
        cap = classify(info(arch={}))
        self.assertEqual(chip_code(info(arch={})), "GA104")
        self.assertEqual(cap.level, READ_ONLY)

    def test_helpers(self):
        self.assertIsNone(architecture_of(None))
        self.assertEqual(architecture_of("AD102").generation, 14)
        self.assertEqual(chip_code(info()), "GA104")


class VerifyTargetTests(unittest.TestCase):
    def test_verify_target_refuses_every_non_validated_gpu(self):
        self.assertEqual(verify_target(info())["codename"], "GA104")
        for bad in (info(**ids(RTX_3070_FE.device_id, 0x39071462)), info(ram_maker="Micron"),
                    info(physical_frame_buffer=16777216),
                    info(name="NVIDIA GeForce RTX 3070 Ti", **ids(0x248210DE, RTX_3070_FE.subsystem_id)),
                    info(arch={"arch": {"GA100": "GA102"}})):
            with self.assertRaises(ScanError):
                verify_target(bad)


if __name__ == "__main__":
    unittest.main()
