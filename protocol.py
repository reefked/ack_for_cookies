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

OFFER_UDP_PORT = 13137
NAME_SIZE = 32             # bytes, padded with 0x00
MAX_PETITION_BYTES = 1024  # applies to petitions only, not to rationales

# Fixed-size parts. Petition and verdict are followed by variable-length text.
OFFER_STRUCT = struct.Struct("!IBH32s")            # cookie, type, port, name
PETITION_HEADER_STRUCT = struct.Struct("!IB32sH")  # cookie, type, name, length
VERDICT_HEADER_STRUCT = struct.Struct("!IBB32sH")  # cookie, type, result, rival, length


class ProtocolError(Exception):
    """A packet does not follow the specification and must be rejected."""


def encode_name(name):
    """Encode a name to at most NAME_SIZE bytes without splitting a character.

    struct pads the result with 0x00 when it packs a "32s" field.
    """
    cut = name.encode("utf-8")[:NAME_SIZE]
    # The cut may leave half a character at the end; "ignore" drops it.
    return cut.decode("utf-8", errors="ignore").encode("utf-8")


def decode_name(raw):
    """Decode a fixed-size name field, dropping the 0x00 padding."""
    # Another team may have cut a name mid-character, so never fail here.
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace")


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
    if cookie != MAGIC_COOKIE:
        raise ProtocolError(f"wrong magic cookie {cookie:#x}")
    if message_type != TYPE_OFFER:
        raise ProtocolError(f"wrong message type {message_type:#x}, expected an offer")
    if tcp_port == 0:
        raise ProtocolError("offer has TCP port 0")
    return tcp_port, decode_name(raw_name)


# TODO (feature/protocol): recv_exact, then petition and verdict functions
