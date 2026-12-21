#!/usr/bin/env python3
"""
terminal.py - the Ration Terminal (the client).

The Terminal moves through three states, forever, until Ctrl+C:

  STARTUP            ask the citizen for a name (once) and a petition
        |
  LOOKING FOR DEPOT  listen on UDP port 13137 until a valid Offer arrives
        |
  WAITING FOR VERDICT connect to that Depot over TCP, send the Petition,
        |             wait for the Verdict (or a failure)
        v
  print the verdict and statistics, then back to STARTUP for a new petition.

If anything fails while waiting (the Depot does not answer, closes the
connection, sends garbage), the Terminal says so, ignores that Depot for a
short while, and goes back to LOOKING with the same petition.

Network code (the functions in the "Network" section) never prints; the
"User interface" section never touches sockets.

Run:  python3 terminal.py
Two Terminals can run on the same machine thanks to SO_REUSEPORT.
"""

import json
import os
import socket
import sys
import time

import protocol as proto
import ui

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
OFFER_WAIT_SLICE_SECONDS = 5        # recvfrom() timeout; we just keep listening after it
UDP_BUFFER_SIZE = 2048
CONNECT_TIMEOUT_SECONDS = 5
SEND_TIMEOUT_SECONDS = 10
VERDICT_TIMEOUT_SECONDS = 300       # rival wait (>=30s) + a slow Overseer with retries
FAILED_DEPOT_COOLDOWN_SECONDS = 15  # ignore a Depot that just failed us, for this long

HERE = os.path.dirname(os.path.abspath(__file__))
BEST_PETITION_FILE = os.path.join(HERE, "best-petition.txt")
HISTORY_FILE = os.path.join(HERE, "petition_history.json")

RESULT_NAMES = {proto.RESULT_GRANTED: "GRANTED", proto.RESULT_DENIED: "DENIED",
                proto.RESULT_UNAVAILABLE: "OVERSEER UNAVAILABLE"}


# ===========================================================================
# Network
# ===========================================================================
def open_offer_socket():
    """UDP socket bound to port 13137 that receives the Depots' broadcast offers.

    SO_REUSEADDR + SO_REUSEPORT must be set BEFORE bind(), otherwise a second
    Terminal on the same machine fails with "Address already in use".
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("", proto.OFFER_UDP_PORT))
    sock.settimeout(OFFER_WAIT_SLICE_SECONDS)
    return sock


def wait_for_offer(sock, ignored_depots):
    """Block until a valid Offer arrives. Returns (ip, tcp_port, depot_name).

    Invalid packets (wrong cookie, wrong type, too short) are silently
    skipped: on a shared network we will hear other teams' traffic.
    Depots in ignored_depots ({(ip, port): until_time}) are skipped too.
    recvfrom() blocks (with a timeout), so this does not busy-wait.
    """
    while True:
        try:
            data, (sender_ip, _sender_port) = sock.recvfrom(UDP_BUFFER_SIZE)
        except socket.timeout:
            continue                    # nothing yet; keep listening
        try:
            tcp_port, depot_name = proto.unpack_offer(data)
        except proto.ProtocolError:
            continue                    # not a valid offer: ignore it
        if ignored_depots.get((sender_ip, tcp_port), 0) > time.monotonic():
            continue
        return sender_ip, tcp_port, depot_name


def request_verdict(depot_ip, depot_port, citizen, petition_text):
    """Connect to a Depot, send the Petition and wait for the Verdict.

    Returns (result, rival_name, rationale). Raises OSError / ConnectionError /
    socket.timeout / ProtocolError on any failure. The connection is always
    closed at the end.
    """
    packet = proto.pack_petition(citizen, petition_text)
    with socket.create_connection((depot_ip, depot_port), timeout=CONNECT_TIMEOUT_SECONDS) as conn:
        conn.settimeout(SEND_TIMEOUT_SECONDS)
        conn.sendall(packet)
        conn.settimeout(VERDICT_TIMEOUT_SECONDS)
        return proto.read_verdict(conn)


# ===========================================================================
# User interface
# ===========================================================================
class TerminalStats:
    """Rations won and lost, win rate, timing, and the harshest rationale."""

    def __init__(self):
        self.rounds = 0
        self.won = 0
        self.lost = 0
        self.unavailable = 0
        self.total_wait = 0.0
        self.harshest = ""          # the longest rationale received on a loss

    def record(self, result, seconds, rationale):
        self.rounds += 1
        self.total_wait += seconds
        if result == proto.RESULT_GRANTED:
            self.won += 1
        elif result == proto.RESULT_DENIED:
            self.lost += 1
            if len(rationale) > len(self.harshest):
                self.harshest = rationale
        else:
            self.unavailable += 1

    def lines(self):
        judged = self.won + self.lost
        rate = 100.0 * self.won / judged if judged else 0.0
        average = self.total_wait / self.rounds if self.rounds else 0.0
        harsh = self.harshest if len(self.harshest) <= 160 else self.harshest[:157] + "..."
        return [
            f"Rations won: {self.won} of {self.rounds}",
            f"Lost: {self.lost}   No verdict: {self.unavailable}   Win rate: {rate:.0f}%",
            f"Average wait for a verdict: {average:.1f}s",
            f"Harshest rationale so far: {harsh or '(none yet)'}",
        ]


class PetitionHistory:
    """Past petitions and whether they won, kept in petition_history.json."""

    def __init__(self, path):
        self.path = path
        self.entries = []           # list of {"text": ..., "result": "GRANTED"/...}
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                self.entries = [e for e in loaded if isinstance(e, dict) and "text" in e]
        except (OSError, ValueError):
            pass                    # no history yet, or a broken file: start fresh

    def add(self, text, result):
        self.entries.append({"text": text, "result": RESULT_NAMES.get(result, "?")})
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.entries, f, ensure_ascii=False, indent=1)
        except OSError:
            pass                    # history is a nice-to-have; never crash for it

    def last(self):
        return self.entries[-1]["text"] if self.entries else None

    def winners(self):
        """Distinct petitions that won, newest first."""
        seen, result = set(), []
        for entry in reversed(self.entries):
            if entry.get("result") == "GRANTED" and entry["text"] not in seen:
                seen.add(entry["text"])
                result.append(entry["text"])
        return result


def read_line(prompt):
    """input() that turns end-of-input (Ctrl+D) into a clean exit."""
    try:
        return input(prompt)
    except EOFError:
        raise KeyboardInterrupt from None


def ask_citizen_name():
    """STARTUP, part 1: the citizen's name (sent as 32 bytes, so long names are cut)."""
    while True:
        name = read_line(ui.color("Citizen name: ", ui.BOLD)).strip()
        if not name:
            ui.say(ui.color("  The Collective needs a name.", ui.RED))
            continue
        on_the_wire = proto.decode_name(proto.encode_name(name))
        if on_the_wire != name:
            ui.say(ui.color(f"  Names are limited to {proto.NAME_FIELD_LEN} bytes; "
                            f"you will be known as {on_the_wire!r}", ui.YELLOW))
        return on_the_wire


def read_best_petition():
    try:
        with open(BEST_PETITION_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def compose_petition(history):
    """STARTUP, part 2: the petition composer.

    Shows the byte count against the 1024-byte limit and offers shortcuts:
      /best   use best-petition.txt
      /last   reuse your previous petition
      /win    reuse a petition that won before
    """
    ui.say(ui.color("Write your petition (one line). Shortcuts: /best  /last  /win", ui.DIM))
    while True:
        text = read_line(ui.color("Petition> ", ui.BOLD)).strip()
        if text == "/best":
            text = read_best_petition() or ""
            if not text:
                ui.say(ui.color("  best-petition.txt not found or empty.", ui.RED))
                continue
        elif text == "/last":
            text = history.last() or ""
            if not text:
                ui.say(ui.color("  No previous petition yet.", ui.RED))
                continue
        elif text == "/win":
            winners = history.winners()
            if not winners:
                ui.say(ui.color("  None of your petitions has won yet.", ui.RED))
                continue
            text = winners[0]

        size = proto.petition_byte_length(text)
        if size < proto.MIN_PETITION_LEN:
            ui.say(ui.color("  An empty petition feeds nobody.", ui.RED))
            continue
        if size > proto.MAX_PETITION_LEN:
            ui.say(ui.color(f"  Too long: {size}/{proto.MAX_PETITION_LEN} bytes "
                            f"(Hebrew letters take 2 bytes each). Shorten it.", ui.RED))
            continue
        ui.say(ui.color(f"  {size}/{proto.MAX_PETITION_LEN} bytes. Petition accepted.", ui.GREEN))
        return text


def show_verdict(result, rival, rationale, seconds):
    """Reveal the verdict: a dramatic pause, the result, then the rationale typed slowly."""
    ui.say(ui.color(ui.OVERSEER_EYE, ui.MAGENTA))
    ui.say(ui.color(f"Your rival was: {rival}   (verdict took {seconds:.1f}s)", ui.DIM))
    ui.dramatic_pause()
    if result == proto.RESULT_GRANTED:
        ui.box("RATION GRANTED", ["You eat tonight."], ui.GREEN)
    elif result == proto.RESULT_DENIED:
        ui.box("RATION DENIED", ["You go hungry tonight."], ui.RED)
    else:
        ui.box("OVERSEER UNAVAILABLE", ["No verdict could be obtained. Try again."], ui.YELLOW)
    ui.say(ui.color("Rationale:", ui.BOLD))
    ui.typewriter(rationale, style=(ui.CYAN,))


# ===========================================================================
# Main loop (the three states)
# ===========================================================================
def run(offer_sock):
    stats = TerminalStats()
    history = PetitionHistory(HISTORY_FILE)
    ignored_depots = {}                     # (ip, port) -> monotonic time until which we skip it

    citizen = ask_citizen_name()
    while True:
        # --- STARTUP: get a petition -------------------------------------
        petition = compose_petition(history)

        while True:
            # --- LOOKING FOR A DEPOT -------------------------------------
            ui.say(ui.color("Terminal started, listening for offers...", ui.BOLD))
            with ui.Spinner("Listening for offers on UDP port 13137"):
                depot_ip, depot_port, depot_name = wait_for_offer(offer_sock, ignored_depots)
            ui.say(ui.color(f"Received offer from Depot {depot_name} at {depot_ip}", ui.GREEN)
                   + ui.color(f" (TCP port {depot_port})", ui.DIM))

            # --- WAITING FOR A VERDICT -----------------------------------
            started = time.monotonic()
            try:
                with ui.Spinner("Petition sent. Waiting for a rival and the Overseer"):
                    result, rival, rationale = request_verdict(depot_ip, depot_port,
                                                               citizen, petition)
                break                       # got a verdict: leave the retry loop
            except (OSError, ConnectionError, proto.ProtocolError) as err:
                # socket.timeout is a subclass of OSError, so timeouts land here too.
                ui.say(ui.color(f"Depot {depot_name} failed us: {err}. "
                                f"Looking for another Depot...", ui.RED))
                ignored_depots[(depot_ip, depot_port)] = (time.monotonic()
                                                          + FAILED_DEPOT_COOLDOWN_SECONDS)

        seconds = time.monotonic() - started
        show_verdict(result, rival, rationale, seconds)
        stats.record(result, seconds, rationale)
        history.add(petition, result)
        ui.box(f"STATISTICS FOR {citizen}", stats.lines(), ui.BLUE)
        ui.say("")


def main():
    ui.say(ui.color(ui.TERMINAL_BANNER, ui.CYAN))
    try:
        offer_sock = open_offer_socket()
    except OSError as err:
        ui.say(ui.color(f"Cannot listen on UDP port {proto.OFFER_UDP_PORT}: {err}", ui.RED))
        return 1
    try:
        run(offer_sock)
    except KeyboardInterrupt:
        ui.say(ui.color("\nTerminal closed. The Collective remembers you.", ui.DIM))
    finally:
        offer_sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
