"""Packet formats shared by the Terminal and the Depot (specification v1.0).

All numbers are big-endian and all text is UTF-8.
"""

import struct

MAGIC_COOKIE = 0xABCDDCBA

# Message types
TYPE_OFFER = 0x2
TYPE_PETITION = 0x3
TYPE_VERDICT = 0x4

# Verdict results, from the receiving Terminal's point of view
RESULT_DENIED = 0x0
RESULT_GRANTED = 0x1
RESULT_UNAVAILABLE = 0xF
VALID_RESULTS = (RESULT_DENIED, RESULT_GRANTED, RESULT_UNAVAILABLE)

OFFER_UDP_PORT = 13137
NAME_SIZE = 32             # bytes, padded with 0x00
MAX_PETITION_BYTES = 1024  # applies to petitions only, not to rationales
MAX_RATIONALE_BYTES = 0xFFFF  # the largest number a 2-byte length field can hold

# Fixed-size parts. Petition and verdict are followed by variable-length text.
OFFER_STRUCT = struct.Struct("!IBH32s")            # cookie, type, port, name
PETITION_HEADER_STRUCT = struct.Struct("!IB32sH")  # cookie, type, name, length
VERDICT_HEADER_STRUCT = struct.Struct("!IBB32sH")  # cookie, type, result, rival, length


class ProtocolError(Exception):
    """A packet does not follow the specification and must be rejected."""


def truncate_utf8(text, max_bytes):
    """Encode text to at most max_bytes bytes of UTF-8 without splitting a character."""
    cut = text.encode("utf-8")[:max_bytes]
    # The cut may leave half a character at the end; "ignore" drops it.
    return cut.decode("utf-8", errors="ignore").encode("utf-8")


def encode_name(name):
    """Encode a name to at most NAME_SIZE bytes without splitting a character.

    struct pads the result with 0x00 when it packs a "32s" field.
    """
    return truncate_utf8(name, NAME_SIZE)


def decode_name(raw):
    """Decode a fixed-size name field, dropping the 0x00 padding."""
    # Another team may have cut a name mid-character, so never fail here.
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace")


def check_header(cookie, message_type, expected_type, packet_name):
    """Raise ProtocolError unless a packet starts with the cookie and the expected type."""
    if cookie != MAGIC_COOKIE:
        raise ProtocolError(f"wrong magic cookie {cookie:#x}")
    if message_type != expected_type:
        raise ProtocolError(
            f"wrong message type {message_type:#x}, expected {packet_name}")


def pack_offer(tcp_port, depot_name):
    """Build the offer packet that a Depot broadcasts over UDP."""
    return OFFER_STRUCT.pack(
        MAGIC_COOKIE, TYPE_OFFER, tcp_port, encode_name(depot_name))


def unpack_offer(packet):
    """Parse an offer and return (tcp_port, depot_name).

    Raises ProtocolError if the packet is not a valid offer.
    """
    if len(packet) != OFFER_STRUCT.size:
        raise ProtocolError(f"offer has {len(packet)} bytes, expected {OFFER_STRUCT.size}")
    cookie, message_type, tcp_port, raw_name = OFFER_STRUCT.unpack(packet)
    check_header(cookie, message_type, TYPE_OFFER, "an offer")
    if tcp_port == 0:
        raise ProtocolError("offer has TCP port 0")
    return tcp_port, decode_name(raw_name)


def recv_exact(sock, n):
    """Read exactly n bytes from a TCP socket and return them.

    TCP is a byte stream, not a sequence of messages: one recv() may return
    only part of what the peer sent, so keep reading until n bytes arrive.
    Raises ConnectionError if the peer closes the connection first.
    A socket timeout is not caught here; it reaches the caller.
    """
    chunks = []
    remaining = n
    while remaining > 0:
        # Ask for at most what is still missing, so that bytes of the
        # next packet stay in the socket for the next call.
        chunk = sock.recv(remaining)
        if not chunk:
            # recv() returns b"" only when the peer has closed the connection.
            raise ConnectionError(
                f"connection closed after {n - remaining} of {n} bytes")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def pack_petition(citizen_name, text):
    """Build the petition packet that a Terminal sends to a Depot over TCP.

    Raises ValueError if the text is not 1 to MAX_PETITION_BYTES bytes of UTF-8.
    """
    data = text.encode("utf-8")
    # The limit counts bytes, not characters: a Hebrew letter takes 2 bytes.
    if not 1 <= len(data) <= MAX_PETITION_BYTES:
        raise ValueError(
            f"petition has {len(data)} bytes, must be 1 to {MAX_PETITION_BYTES}")
    header = PETITION_HEADER_STRUCT.pack(
        MAGIC_COOKIE, TYPE_PETITION, encode_name(citizen_name), len(data))
    return header + data


def read_petition(sock):
    """Read one petition from a TCP socket and return (citizen_name, text).

    Raises ProtocolError if the petition is not valid, and ConnectionError
    if the Terminal closes the connection in the middle of it.
    """
    header = recv_exact(sock, PETITION_HEADER_STRUCT.size)
    cookie, message_type, raw_name, length = PETITION_HEADER_STRUCT.unpack(header)
    check_header(cookie, message_type, TYPE_PETITION, "a petition")
    # Check the length before reading the text, so that a bad length is
    # rejected at once instead of making us wait for bytes that may never come.
    if not 1 <= length <= MAX_PETITION_BYTES:
        raise ProtocolError(
            f"petition length {length}, must be 1 to {MAX_PETITION_BYTES}")
    # Another team's Terminal may have cut its text mid-character, so never fail here.
    text = recv_exact(sock, length).decode("utf-8", errors="replace")
    return decode_name(raw_name), text


def pack_verdict(result, rival_name, rationale):
    """Build the verdict packet that a Depot sends to a Terminal over TCP.

    A rationale longer than MAX_RATIONALE_BYTES is cut, so that a long answer
    from the Overseer never stops the Depot from sending a verdict.
    Raises ValueError if result is not one of VALID_RESULTS.
    """
    if result not in VALID_RESULTS:
        raise ValueError(f"unknown verdict result {result!r}")
    data = truncate_utf8(rationale, MAX_RATIONALE_BYTES)
    header = VERDICT_HEADER_STRUCT.pack(
        MAGIC_COOKIE, TYPE_VERDICT, result, encode_name(rival_name), len(data))
    return header + data


def read_verdict(sock):
    """Read one verdict from a TCP socket and return (result, rival_name, rationale).

    Raises ProtocolError if the verdict is not valid, and ConnectionError
    if the Depot closes the connection in the middle of it.
    """
    header = recv_exact(sock, VERDICT_HEADER_STRUCT.size)
    cookie, message_type, result, raw_name, length = VERDICT_HEADER_STRUCT.unpack(header)
    check_header(cookie, message_type, TYPE_VERDICT, "a verdict")
    if result not in VALID_RESULTS:
        raise ProtocolError(f"unknown verdict result {result:#x}")
    # No length check here: the 1024 limit is for petitions only, and a
    # 2-byte field can never hold more than MAX_RATIONALE_BYTES anyway.
    rationale = recv_exact(sock, length).decode("utf-8", errors="replace")
    return result, decode_name(raw_name), rationale
