"""Exercise the EQ Flash step using only synthetic neutralization receipts and memory-backed HID."""

import json
from unittest import TestCase

from hardware_lab import baseline, checkpoint as cp, neutral_flash_once as flash, neutral_for_flash
from tests import test_neutral_for_flash
from tests.test_neutral_once import NeutralDevice


FLASH = bytes((0x4B, 1, 1, 0)).ljust(64, b"\0")


class FlashDevice(NeutralDevice):
    def write(self, packet):
        if packet[1] == 128:
            return super().write(packet)
        if packet != FLASH:
            raise AssertionError("Unexpected configuration command")
        self.writes.append(packet)
        self.settings.append(packet)
        self.applied = True
        if self.opaque_drift:
            key = self.queries[2]
            self.active[key] = self.active[key][:-1] + b"\xff"
        return 12 if self.bad_return_at else len(packet)


class NeutralFlashTests(TestCase):
    def setUp(self):
        chain = test_neutral_for_flash.NeutralForFlashTests()
        self.addCleanup(chain.doCleanups)
        chain.setUp()
        chain.select(chain.f7_replies)
        chain.prepare()
        chain.execute()
        self.source = chain.ticket
        self.ticket = self.source.parent / "save"
        self.ref = cp.load_checkpoint(self.source / "after/capture.json")
        self.device = FlashDevice(self.ref.report)
        self.waits = []

    def prepare(self):
        return flash.prepare(source=self.source, ticket=self.ticket)

    def execute(self, answer=flash.CONFIRMATION):
        return flash.execute(self.device, source=self.source, ticket=self.ticket, confirm=lambda _: answer,
                             sleeper=self.waits.append)

    def receipt(self):
        return flash._saved(self.ticket / "result.json")[0]

    def test_fixed_flash_once_and_exact_readback(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.execute(neutral_for_flash.CONFIRMATION)
        self.assertEqual(self.device.writes, [])
        result = self.execute()
        self.assertEqual(self.device.writes, self.device.queries + [FLASH] + self.device.queries)
        self.assertEqual(self.waits, [0.510])
        self.assertEqual((result["status"], result["flashSubmission"], result["reconnectRetention"]),
                         ("readback-complete", "submitted", "unmeasured"))
        self.assertEqual(result["comparison"]["equalPayloadBytes"], 693)
        self.assertEqual(json.loads((self.ticket / "attempt.json").read_bytes())["payloadHex"], FLASH[1:].hex())
        self.assertEqual(json.loads((self.ticket / "returned.json").read_bytes())["byteCount"], 64)
        with self.assertRaises(ValueError):
            self.execute()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.device.settings, [FLASH])

    def test_rejects_changed_neutralization_receipt_or_journal(self):
        self.prepare()
        log = self.source / "settings.jsonl"
        log.write_bytes(log.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "journal"):
            self.execute()
        self.assertEqual(self.device.writes, [])

    def test_rejects_prior_mismatch_even_with_updated_digest(self):
        result = self.source / "result.json"
        receipt, _ = flash._saved(result)
        receipt["status"] = "readback-mismatch"
        result.unlink()
        baseline.save(result, baseline.encode(receipt))
        with self.assertRaisesRegex(ValueError, "completed neutralization"):
            self.prepare()
        self.assertFalse(self.ticket.exists())

    def test_opaque_live_preflight_drift_never_requests_flash(self):
        self.prepare()
        key = self.device.queries[6]
        self.device.active[key] = self.device.active[key][:-1] + b"\x04"
        with self.assertRaisesRegex(ValueError, "before Flash"):
            self.execute()
        self.assertEqual(self.device.writes, self.device.queries)
        self.assertFalse((self.ticket / "attempt.json").exists())
        self.assertEqual(self.receipt()["attemptedSettingWrites"], 0)

    def test_short_submission_records_unknown_and_cannot_retry(self):
        self.prepare()
        self.device.bad_return_at = 1
        with self.assertRaisesRegex(ValueError, "outcome unknown"):
            self.execute()
        result = self.receipt()
        self.assertEqual((result["flashSubmission"], result["hidWriteCount"]), ("uncertain", 12))
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.settings, [FLASH])

    def test_incomplete_postread_preserves_submission(self):
        self.prepare()
        self.device.drop_last_read = True
        with self.assertRaisesRegex(ValueError, "HID response"):
            self.execute()
        self.assertEqual(self.receipt()["flashSubmission"], "submitted")
        self.assertEqual(self.receipt()["status"], "stopped")
        self.assertEqual(self.device.settings, [FLASH])

    def test_postread_drift_recorded_separately_from_flash_submission(self):
        self.prepare()
        self.device.opaque_drift = True
        result = self.execute()
        self.assertEqual(result["status"], "readback-mismatch")
        self.assertEqual(result["comparison"]["equalPayloadBytes"], 692)
        self.assertEqual(result["flashSubmission"], "submitted")
        self.assertEqual(self.device.settings, [FLASH])
