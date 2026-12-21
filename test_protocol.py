"""Unit tests for protocol.py. Run with: python -m unittest"""

import unittest

import protocol


class OfferTests(unittest.TestCase):
    """Encoding, decoding and rejecting offer packets."""

    def test_exact_bytes(self):
        expected = bytes.fromhex("abcddcba" "02" "1f90") + b"Static" + b"\x00" * 26
        self.assertEqual(protocol.pack_offer(8080, "Static"), expected)

    def test_round_trip(self):
        packet = protocol.pack_offer(50000, "תקשיב רגע")
        self.assertEqual(protocol.unpack_offer(packet), (50000, "תקשיב רגע"))

    def test_long_hebrew_name_is_not_split(self):
        # One ASCII byte shifts the 2-byte letters, so byte 32 falls mid-letter.
        packet = protocol.pack_offer(50000, "a" + "ש" * 40)
        self.assertEqual(len(packet), 39)
        self.assertEqual(protocol.unpack_offer(packet)[1], "a" + "ש" * 15)

    def test_name_cut_by_another_team_does_not_crash(self):
        packet = protocol.pack_offer(50000, "")[:7] + ("a" + "ש" * 16).encode()[:32]
        self.assertTrue(protocol.unpack_offer(packet)[1].startswith("a" + "ש" * 15))

    def test_bad_packets_are_rejected(self):
        good = protocol.pack_offer(50000, "Static")
        bad_packets = {
            "empty": b"",
            "too short": good[:-1],
            "too long": good + b"x",
            "wrong cookie": b"\x00" + good[1:],
            "wrong type": good[:4] + b"\x03" + good[5:],
            "port zero": good[:5] + b"\x00\x00" + good[7:],
        }
        for reason, packet in bad_packets.items():
            with self.subTest(reason), self.assertRaises(protocol.ProtocolError):
                protocol.unpack_offer(packet)


if __name__ == "__main__":
    unittest.main()
