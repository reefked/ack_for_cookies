"""Unit tests for protocol.py. Run with: python -m unittest"""

import socket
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


class FakeSocket:
    """Stands in for a TCP socket that hands out at most max_chunk bytes per recv()."""

    def __init__(self, data, max_chunk):
        self.data = data
        self.max_chunk = max_chunk
        self.recv_calls = 0

    def recv(self, bufsize):
        self.recv_calls += 1
        size = min(bufsize, self.max_chunk)
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


class RecvExactTests(unittest.TestCase):
    """Reading exactly n bytes from a TCP stream."""

    def test_data_split_over_many_recv_calls(self):
        sock = FakeSocket(b"abcdefg", max_chunk=2)
        self.assertEqual(protocol.recv_exact(sock, 7), b"abcdefg")
        self.assertEqual(sock.recv_calls, 4)  # 2 + 2 + 2 + 1 bytes

    def test_does_not_read_into_the_next_packet(self):
        sock = FakeSocket(b"abcdef", max_chunk=100)
        self.assertEqual(protocol.recv_exact(sock, 4), b"abcd")
        self.assertEqual(sock.data, b"ef")  # still waiting in the socket

    def test_zero_bytes_does_not_call_recv(self):
        sock = FakeSocket(b"abc", max_chunk=100)
        self.assertEqual(protocol.recv_exact(sock, 0), b"")
        self.assertEqual(sock.recv_calls, 0)

    def test_peer_closes_early(self):
        for sent in (b"", b"ab"):
            with self.subTest(sent=sent):
                reader, writer = socket.socketpair()
                with reader:
                    writer.sendall(sent)
                    writer.close()
                    with self.assertRaises(ConnectionError):
                        protocol.recv_exact(reader, 5)

    def test_timeout_reaches_the_caller(self):
        reader, writer = socket.socketpair()
        with reader, writer:
            reader.settimeout(0.1)
            writer.sendall(b"ab")
            with self.assertRaises(socket.timeout):
                protocol.recv_exact(reader, 5)


def read_one_byte_at_a_time(read_function, data):
    """Run read_petition or read_verdict on data that arrives one byte per recv()."""
    return read_function(FakeSocket(data, max_chunk=1))


class PetitionTests(unittest.TestCase):
    """Encoding, reading and rejecting petition packets."""

    def test_exact_bytes(self):
        expected = (bytes.fromhex("abcddcba" "03") + b"Ada" + b"\x00" * 29
                    + bytes.fromhex("0002") + b"Hi")
        self.assertEqual(protocol.pack_petition("Ada", "Hi"), expected)

    def test_round_trip_hebrew(self):
        packet = protocol.pack_petition("רגע", "תנו לי לחם, תיקנתי את הנתב")
        self.assertEqual(read_one_byte_at_a_time(protocol.read_petition, packet),
                         ("רגע", "תנו לי לחם, תיקנתי את הנתב"))

    def test_limit_counts_bytes_not_characters(self):
        # 512 Hebrew letters are 1024 bytes: allowed.
        packet = protocol.pack_petition("Ada", "ש" * 512)
        self.assertEqual(protocol.read_petition(FakeSocket(packet, 2000))[1], "ש" * 512)
        # One more ASCII byte makes 1025 bytes, though only 513 characters.
        for text in ("", "a" * 1025, "a" + "ש" * 512):
            with self.subTest(length=len(text.encode())), self.assertRaises(ValueError):
                protocol.pack_petition("Ada", text)

    def test_two_petitions_in_one_stream(self):
        sock = FakeSocket(protocol.pack_petition("Ada", "first")
                          + protocol.pack_petition("Boris", "second"), max_chunk=1000)
        self.assertEqual(protocol.read_petition(sock), ("Ada", "first"))
        self.assertEqual(protocol.read_petition(sock), ("Boris", "second"))

    def test_bad_petitions_are_rejected(self):
        good = protocol.pack_petition("Ada", "Hi")
        bad_packets = {
            "wrong cookie": b"\x00" + good[1:],
            "wrong type": good[:4] + b"\x04" + good[5:],
            "length 0": good[:37] + b"\x00\x00",
            "length 1025": good[:37] + b"\x04\x01" + b"x" * 1025,
        }
        for reason, packet in bad_packets.items():
            with self.subTest(reason), self.assertRaises(protocol.ProtocolError):
                read_one_byte_at_a_time(protocol.read_petition, packet)

    def test_terminal_disconnects_mid_petition(self):
        good = protocol.pack_petition("Ada", "Hello")
        for cut in (10, len(good) - 1):  # inside the header, inside the text
            with self.subTest(cut=cut), self.assertRaises(ConnectionError):
                read_one_byte_at_a_time(protocol.read_petition, good[:cut])

    def test_text_cut_mid_character_does_not_crash(self):
        good = protocol.pack_petition("Ada", "ab")
        packet = good[:37] + b"\x00\x03" + "aש".encode()[:2] + b"b"
        self.assertTrue(read_one_byte_at_a_time(protocol.read_petition, packet)[1].startswith("a"))


class VerdictTests(unittest.TestCase):
    """Encoding, reading and rejecting verdict packets."""

    def test_exact_bytes(self):
        expected = (bytes.fromhex("abcddcba" "04" "01") + b"Boris" + b"\x00" * 27
                    + bytes.fromhex("0005") + b"Fixed")
        packet = protocol.pack_verdict(protocol.RESULT_GRANTED, "Boris", "Fixed")
        self.assertEqual(packet, expected)

    def test_round_trip_every_result(self):
        for result in protocol.VALID_RESULTS:
            with self.subTest(result=result):
                packet = protocol.pack_verdict(result, "בוריס", "הנימוק")
                self.assertEqual(read_one_byte_at_a_time(protocol.read_verdict, packet),
                                 (result, "בוריס", "הנימוק"))

    def test_rationale_may_be_longer_than_1024_bytes(self):
        rationale = "x" * 5000
        packet = protocol.pack_verdict(protocol.RESULT_DENIED, "Ada", rationale)
        self.assertEqual(protocol.read_verdict(FakeSocket(packet, 10000))[2], rationale)

    def test_empty_rationale(self):
        packet = protocol.pack_verdict(protocol.RESULT_UNAVAILABLE, "Ada", "")
        self.assertEqual(protocol.read_verdict(FakeSocket(packet, 100)),
                         (protocol.RESULT_UNAVAILABLE, "Ada", ""))

    def test_too_long_rationale_is_cut_without_splitting_a_letter(self):
        # 40000 letters are 80000 bytes; 65535 would fall mid-letter, so 65534 remain.
        packet = protocol.pack_verdict(protocol.RESULT_DENIED, "Ada", "ש" * 40000)
        self.assertEqual(len(packet), protocol.VERDICT_HEADER_STRUCT.size + 65534)
        self.assertEqual(protocol.read_verdict(FakeSocket(packet, 100000))[2], "ש" * 32767)

    def test_pack_rejects_unknown_result(self):
        with self.assertRaises(ValueError):
            protocol.pack_verdict(0x2, "Ada", "Hi")

    def test_bad_verdicts_are_rejected(self):
        good = protocol.pack_verdict(protocol.RESULT_GRANTED, "Ada", "Hi")
        bad_packets = {
            "wrong cookie": b"\x00" + good[1:],
            "wrong type": good[:4] + b"\x03" + good[5:],
            "unknown result": good[:5] + b"\x02" + good[6:],
        }
        for reason, packet in bad_packets.items():
            with self.subTest(reason), self.assertRaises(protocol.ProtocolError):
                read_one_byte_at_a_time(protocol.read_verdict, packet)

    def test_depot_disconnects_mid_verdict(self):
        good = protocol.pack_verdict(protocol.RESULT_GRANTED, "Ada", "Because")
        with self.assertRaises(ConnectionError):
            read_one_byte_at_a_time(protocol.read_verdict, good[:-1])


if __name__ == "__main__":
    unittest.main()
