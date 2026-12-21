"""Print every UDP packet that arrives on the offer port, valid or not.

A test tool: shows our Depot's offers and those of other teams, and why a
packet is rejected. Can run next to a Terminal thanks to SO_REUSEPORT.

Run from the project folder:  python3 tools/listen_offers.py
"""

import os
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import protocol  # noqa: E402  (imported after fixing the path)

BUFFER_SIZE = 2048


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("", protocol.OFFER_UDP_PORT))
    print(f"Listening on UDP port {protocol.OFFER_UDP_PORT}. Ctrl+C to stop.")
    try:
        while True:
            data, (ip, port) = sock.recvfrom(BUFFER_SIZE)
            stamp = time.strftime("%H:%M:%S")
            try:
                tcp_port, name = protocol.unpack_offer(data)
                print(f"{stamp}  OFFER from {ip}: Depot {name!r}, TCP port {tcp_port}")
            except protocol.ProtocolError as err:
                print(f"{stamp}  rejected {len(data)} bytes from {ip}:{port}: {err}")
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()


if __name__ == "__main__":
    main()
