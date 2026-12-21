"""The Depot (server): sends offers, pairs petitions and returns verdicts.

Chunk D2: offers (D1) + the Depot accepts TCP connections. Each Terminal
gets its own thread, which reads one petition and prints it. There is no
pairing yet, so the Depot then closes the connection without a verdict.

Run:  python3 depot.py [--name "Our Depot"] [--port 5005]
Stop: Ctrl+C
"""

import argparse
import logging
import socket
import sys
import threading
import time

import protocol

# ---------------------------------------------------------------------------
# Configuration (no constants inside the code below)
# ---------------------------------------------------------------------------
DEFAULT_DEPOT_NAME = "Depot of the Resistance"
DEFAULT_TCP_PORT = 0                 # 0 = let the OS choose a free port; it goes in the offer
BROADCAST_ADDRESS = "<broadcast>"    # Python's name for 255.255.255.255
OFFER_INTERVAL_SECONDS = 1
LISTEN_BACKLOG = 32
PETITION_READ_TIMEOUT_SECONDS = 15   # a Terminal that connects but sends nothing is dropped
ACCEPT_ERROR_PAUSE_SECONDS = 0.5     # pause after an accept() error, so errors cannot spin the CPU
IP_PROBE_HOST = "172.30.0.1"         # the Overseer; used only to find our own IP address

log = logging.getLogger("depot")


def get_local_ip():
    """Return the IP address of the interface that reaches the lab network.

    Connecting a UDP socket sends nothing: it only asks the OS which local
    address it would use to reach IP_PROBE_HOST.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((IP_PROBE_HOST, 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def open_sockets(tcp_port):
    """Create the TCP socket that will accept petitions and the UDP socket for offers."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # SO_REUSEADDR lets us restart the Depot at once on the same port.
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("", tcp_port))
    server_sock.listen(LISTEN_BACKLOG)

    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # Without SO_BROADCAST the OS refuses to send to a broadcast address.
    udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    return server_sock, udp_sock


def offer_loop(udp_sock, offer_packet, stop):
    """Offer thread: broadcast the offer now, then every OFFER_INTERVAL_SECONDS.

    stop.wait() sleeps for the interval (no busy-waiting) and returns True
    only when the main thread asks us to stop.
    """
    while True:
        try:
            udp_sock.sendto(offer_packet, (BROADCAST_ADDRESS, protocol.OFFER_UDP_PORT))
        except OSError as err:
            log.warning("could not send offer: %s", err)
        if stop.wait(OFFER_INTERVAL_SECONDS):
            return


def close_quietly(sock):
    """Close a socket, ignoring errors (it may already be broken)."""
    try:
        sock.close()
    except OSError:
        pass


def handle_terminal(conn, address):
    """Terminal thread: read one petition from this Terminal.

    Anything wrong (bad cookie or type, bad length, the Terminal closing the
    connection in the middle, or sending nothing for too long) only drops
    THIS connection; the Depot goes on serving everybody else.
    """
    who = f"{address[0]}:{address[1]}"
    try:
        conn.settimeout(PETITION_READ_TIMEOUT_SECONDS)
        try:
            citizen, text = protocol.read_petition(conn)
        except (protocol.ProtocolError, ConnectionError, OSError) as err:
            # socket.timeout is a subclass of OSError, so a silent Terminal lands here too.
            log.warning("dropped connection from %s: %s", who, err)
            return
        print(f"  Petition from {citizen!r} ({who}), {len(text.encode('utf-8'))} bytes: {text[:60]!r}")
        # Chunk D2: no pairing yet, so the connection is closed without a verdict.
    finally:
        close_quietly(conn)


def accept_loop(server_sock):
    """Accept thread: wait in accept() and start one thread per Terminal."""
    while True:
        try:
            conn, address = server_sock.accept()
        except OSError as err:
            log.error("accept failed: %s", err)
            time.sleep(ACCEPT_ERROR_PAUSE_SECONDS)
            continue
        threading.Thread(target=handle_terminal, args=(conn, address), daemon=True,
                         name=f"terminal-{address[0]}:{address[1]}").start()


def parse_args():
    parser = argparse.ArgumentParser(description="Ration Depot (server)")
    parser.add_argument("--name", default=DEFAULT_DEPOT_NAME, help="name sent in the offer")
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT,
                        help="TCP port for petitions (0 = any free port)")
    return parser.parse_args()


def main():
    """Run the Depot until it is stopped manually."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s",
                        datefmt="%H:%M:%S")
    args = parse_args()
    try:
        server_sock, udp_sock = open_sockets(args.port)
    except OSError as err:
        print(f"Cannot open sockets: {err}")
        return 1
    tcp_port = server_sock.getsockname()[1]
    print(f"Depot started, listening on IP address {get_local_ip()}")
    print(f"  name: {args.name!r}   TCP port: {tcp_port}")

    stop = threading.Event()
    offer_packet = protocol.pack_offer(tcp_port, args.name)
    offers = threading.Thread(target=offer_loop, args=(udp_sock, offer_packet, stop),
                              name="offers", daemon=True)
    offers.start()
    threading.Thread(target=accept_loop, args=(server_sock,), name="accept", daemon=True).start()
    print("  Sending offers every second and accepting petitions. Press Ctrl+C to stop.")

    try:
        stop.wait()                     # the main thread sleeps until Ctrl+C
    except KeyboardInterrupt:
        stop.set()
        print("\nDepot stopped.")
    finally:
        server_sock.close()
        udp_sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
