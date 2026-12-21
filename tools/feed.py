"""A scripted Terminal for testing a Depot without typing.

Run from the project folder:
  python3 tools/feed.py HOST PORT NAME "petition text"   # send a petition, print the verdict
  python3 tools/feed.py HOST PORT --garbage               # bytes with a wrong magic cookie
  python3 tools/feed.py HOST PORT --half                  # half a petition, then hang up
  python3 tools/feed.py HOST PORT --silent                # connect and send nothing
"""

import os
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import protocol  # noqa: E402  (imported after fixing the path)

VERDICT_TIMEOUT_SECONDS = 300
SILENT_SECONDS = 20


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return
    host, port, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    with socket.create_connection((host, port), timeout=VERDICT_TIMEOUT_SECONDS) as conn:
        try:
            if mode == "--garbage":
                conn.sendall(b"\x00\x11\x22\x33" + b"x" * 60)
                print("sent garbage; depot answered:", conn.recv(100))
            elif mode == "--half":
                conn.sendall(protocol.pack_petition("Halfway Harry", "I will not finish")[:20])
                print("sent half a petition and hung up")
            elif mode == "--silent":
                print(f"connected; staying silent for {SILENT_SECONDS}s")
                time.sleep(SILENT_SECONDS)
                print("depot answered:", conn.recv(100))
            else:
                conn.sendall(protocol.pack_petition(mode, sys.argv[4]))
                result, rival, rationale = protocol.read_verdict(conn)
                print(f"{mode}: result={result:#x} rival={rival!r}\n  {rationale}")
        except (ConnectionError, protocol.ProtocolError, OSError) as err:
            print(f"{mode}: the depot closed or broke the connection: {err}")


if __name__ == "__main__":
    main()
