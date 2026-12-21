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

# TODO (feature/protocol): pack/unpack functions, recv_exact, read_petition, read_verdict
