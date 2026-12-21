"""The Depot (server): sends offers, pairs petitions and returns verdicts.

What it does, forever, until stopped with Ctrl+C:
  1. Broadcasts an Offer over UDP once a second, so Terminals can find it.
  2. Accepts TCP connections from Terminals (any team's).
  3. Reads one Petition from each Terminal.
  4. Pairs petitions two by two. If a petition waits RIVAL_WAIT_SECONDS
     (at least 30) without a rival, pairs it with a fake rival.
  5. Asks the Overseer (HTTP) to judge each pair, without blocking anything else.
  6. Sends each of the two Terminals a Verdict, then closes the connection.

Threads (the Overseer takes seconds to answer, so nothing may wait for it):
  * offer thread       - sends the UDP offer every second
  * accept thread      - waits in accept() and starts one thread per Terminal
  * terminal threads   - one per connected Terminal: read its petition, wait
                         for its verdict, send it
  * matchmaker thread  - pairs waiting petitions, starts a judge thread per pair
  * judge threads      - one per pair: talks to the Overseer
  * dashboard thread   - prints statistics every DASHBOARD_INTERVAL_SECONDS
The main thread only starts everything and waits for Ctrl+C.

Run:  python3 depot.py [--name "My Depot"] [--port 0]
"""

import argparse
import logging
import os
import re
import select
import socket
import sys
import threading
import time
import urllib.parse

import overseer_client
import protocol
import ui

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DEFAULT_DEPOT_NAME = "Ack for cookies"
DEFAULT_TCP_PORT = 0                    # 0 = let the OS pick a free port; it goes in the offer
BROADCAST_ADDRESS = "<broadcast>"       # Python's name for 255.255.255.255
OFFER_INTERVAL_SECONDS = 1.0
LISTEN_BACKLOG = 32
PETITION_READ_TIMEOUT_SECONDS = 15      # a Terminal that connects but does not send is dropped
VERDICT_SEND_TIMEOUT_SECONDS = 10
RIVAL_WAIT_SECONDS = 30                 # the assignment says: at least 30 seconds
MIN_RIVAL_WAIT_SECONDS = 30
ALIVE_CHECK_INTERVAL_SECONDS = 2        # how often waiting Terminals are checked for disconnects
DASHBOARD_INTERVAL_SECONDS = 30
ACCEPT_ERROR_PAUSE_SECONDS = 0.5        # pause after an accept() error, so errors cannot spin the CPU

ANONYMOUS_NAME = "Anonymous"            # used when a Terminal sends an empty citizen name
FAKE_RIVAL_NAME = "Unit 7 (decommissioned)"
WORST_PETITION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worst-petition.txt")
FALLBACK_WORST_PETITION = "I do not work. I do not plan to work. Give me food anyway."
# The Overseer's host, taken from overseer_client.py so the address is defined only once.
OVERSEER_HOST = urllib.parse.urlsplit(overseer_client.OVERSEER_BASE_URL).hostname
# "petition 0" / "petitioner 1" (and so on) in the Overseer's rationale, so we can put the names in.
PETITION_REFERENCE = re.compile(r"\bpetition(?:er)?\s*([01])\b", re.IGNORECASE)
UNAVAILABLE_MESSAGE = ("The Overseer did not answer. The Depot apologises on behalf of the "
                       "Collective. Nobody eats from this pair; please try again.")

log = logging.getLogger("depot")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
class Petition:
    """One petition waiting for its verdict.

    The Terminal's own thread waits on `ready`; the judge thread fills
    `verdict` with (result, rival_name, rationale) and sets `ready`.
    A fake rival has no socket.
    """

    def __init__(self, citizen, text, sock=None, address=None):
        self.citizen = citizen
        self.text = text
        self.sock = sock
        self.address = address
        self.arrived = time.monotonic()
        self.verdict = None
        self.ready = threading.Event()

    @property
    def is_fake(self):
        return self.sock is None

    def deliver(self, verdict):
        """Hand the verdict to the Terminal's thread (None = no verdict, just close).

        Only the first call counts, so a fallback verdict can never replace
        one that was already given.
        """
        if not self.ready.is_set():
            self.verdict = verdict
            self.ready.set()


class DepotStats:
    """Counters for the dashboard. Many threads update them, so a lock protects them."""

    def __init__(self):
        self._lock = threading.Lock()
        self.started = time.monotonic()
        self.terminals_served = 0
        self.bad_petitions = 0
        self.disconnected_while_waiting = 0
        self.pairs_judged = 0
        self.fake_rivals = 0
        self.unavailable_verdicts = 0         # pairs that got result 0xF
        self.slowest_verdict = 0.0
        self.total_verdict_time = 0.0

    def add(self, field, amount=1):
        """Add to a counter, thread-safely."""
        with self._lock:
            setattr(self, field, getattr(self, field) + amount)

    def record_verdict(self, seconds):
        with self._lock:
            self.pairs_judged += 1
            self.total_verdict_time += seconds
            self.slowest_verdict = max(self.slowest_verdict, seconds)

    def lines(self, waiting_now):
        """The dashboard text, as a list of lines.

        The Overseer numbers (errors survived, 429 answers) are counted inside
        overseer_client.py, where the retries happen, so we read them from there.
        """
        overseer = overseer_client.overseer_stats()
        with self._lock:
            uptime = int(time.monotonic() - self.started)
            average = self.total_verdict_time / self.pairs_judged if self.pairs_judged else 0.0
            return [
                f"Uptime:                     {uptime // 60}m {uptime % 60}s",
                f"Terminals served:           {self.terminals_served}",
                f"Waiting for a rival now:    {waiting_now}",
                f"Pairs judged:               {self.pairs_judged}",
                f"Fake rivals created:        {self.fake_rivals}",
                f"Pairs with no verdict (0xF): {self.unavailable_verdicts}",
                f"Overseer errors survived:   {overseer['errors_survived']}",
                f"Overseer rate limits (429): {overseer['rate_limited']}",
                f"Bad / dropped petitions:    {self.bad_petitions}",
                f"Left while waiting:         {self.disconnected_while_waiting}",
                f"Average verdict time:       {average:.1f}s",
                f"Slowest verdict of the night: {self.slowest_verdict:.1f}s",
            ]


stats = DepotStats()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_worst_petition():
    """Read the fake rival's petition from worst-petition.txt (1..1024 bytes)."""
    try:
        with open(WORST_PETITION_FILE, encoding="utf-8") as f:
            text = f.read().strip()
    except OSError as err:
        log.warning("cannot read %s (%s); using the built-in fake petition", WORST_PETITION_FILE, err)
        return FALLBACK_WORST_PETITION
    if not 1 <= len(text.encode("utf-8")) <= protocol.MAX_PETITION_BYTES:
        log.warning("%s is empty or longer than %d bytes; using the built-in one",
                    WORST_PETITION_FILE, protocol.MAX_PETITION_BYTES)
        return FALLBACK_WORST_PETITION
    return text


def get_local_ip():
    """Return the IP address of the interface that reaches the lab network.

    Connecting a UDP socket sends nothing: it only asks the OS which local
    address it would use to reach the Overseer.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((OVERSEER_HOST, 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def connection_is_alive(sock):
    """Check, without blocking, whether a waiting Terminal is still connected.

    select() with timeout 0 tells us if the socket is readable. MSG_PEEK
    looks at the data without consuming it.

    recv() returning b"" only means the Terminal will not SEND any more. A
    Terminal may close just its sending side after the petition
    (shutdown(SHUT_WR)) and still wait for the verdict, so b"" does NOT
    count as gone. Only an error (for example a reset) means the Terminal
    is really gone. If a Terminal that sent b"" has in fact left, sending
    its verdict later fails, and handle_terminal() handles that.
    """
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        if readable:
            sock.recv(1, socket.MSG_PEEK)
        return True
    except (OSError, ValueError):
        return False


def name_the_citizens(rationale, citizen0, citizen1):
    """Replace "petition 0" / "petition 1" in the rationale with the citizens' names.

    The Overseer sometimes writes "petitioner 0" instead; that is replaced too.
    Both numbers are replaced in ONE pass. Replacing "petition 0" first and then
    "petition 1" would break when a citizen is creatively named, say,
    "petition 1": the second step would also replace the name inserted by
    the first. A function as the replacement also keeps names with "\\"
    in them from being read as regex syntax.
    """
    names = (citizen0, citizen1)
    return PETITION_REFERENCE.sub(lambda match: names[int(match.group(1))], rationale)


def close_quietly(sock):
    """Close a socket, ignoring errors (it may already be broken)."""
    try:
        sock.close()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------
class Matchmaker:
    """The shared waiting list. Pairs petitions as they arrive.

    Terminal threads call add(). The matchmaker thread runs run(): it sleeps
    on a Condition until something changes (a new petition, or the oldest
    petition's rival time running out), so it never busy-waits.
    """

    def __init__(self, rival_wait_seconds, fake_petition_text):
        self._waiting = []
        self._cond = threading.Condition()
        self._rival_wait = rival_wait_seconds
        self._fake_text = fake_petition_text

    def add(self, petition):
        with self._cond:
            self._waiting.append(petition)
            self._cond.notify()

    def waiting_count(self):
        with self._cond:
            return len(self._waiting)

    def _drop_disconnected(self):
        """Remove Terminals that left while waiting. Called with the lock held."""
        alive = []
        for petition in self._waiting:
            if connection_is_alive(petition.sock):
                alive.append(petition)
            else:
                stats.add("disconnected_while_waiting")
                ui.say(ui.color(f"  {petition.citizen} left before a rival arrived", ui.DIM))
                petition.deliver(None)
        self._waiting = alive

    def _next_pair(self):
        """Block until a pair is ready and return it as (petition0, petition1)."""
        with self._cond:
            while True:
                self._drop_disconnected()
                if len(self._waiting) >= 2:
                    return self._waiting.pop(0), self._waiting.pop(0)
                if len(self._waiting) == 1:
                    lonely = self._waiting[0]
                    time_left = lonely.arrived + self._rival_wait - time.monotonic()
                    if time_left <= 0:
                        self._waiting.pop(0)
                        stats.add("fake_rivals")
                        ui.say(ui.color(f"  No rival for {lonely.citizen} after "
                                        f"{self._rival_wait:.0f}s: summoning {FAKE_RIVAL_NAME}",
                                        ui.MAGENTA))
                        return lonely, Petition(FAKE_RIVAL_NAME, self._fake_text)
                    self._cond.wait(min(time_left, ALIVE_CHECK_INTERVAL_SECONDS))
                else:
                    self._cond.wait()       # nobody waiting: sleep until add() notifies

    def run(self):
        """Matchmaker thread: forever take the next pair and judge it in a new thread."""
        while True:
            pair = self._next_pair()
            threading.Thread(target=judge_pair, args=pair, daemon=True,
                             name=f"judge-{pair[0].citizen}").start()


# ---------------------------------------------------------------------------
# Judging
# ---------------------------------------------------------------------------
def judge_pair(petition0, petition1):
    """Judge thread: judge one pair, and make sure both sides always get an answer.

    Any unexpected error (not only OverseerError) would otherwise leave both
    Terminals waiting until their timeout, so everything is caught here and
    turned into result 0xF.
    """
    try:
        _judge(petition0, petition1)
    except Exception:              # deliberately broad: this thread must never die silently
        log.exception("unexpected error while judging %s vs %s", petition0.citizen, petition1.citizen)
        stats.add("unavailable_verdicts")
        petition0.deliver((protocol.RESULT_UNAVAILABLE, petition1.citizen, UNAVAILABLE_MESSAGE))
        petition1.deliver((protocol.RESULT_UNAVAILABLE, petition0.citizen, UNAVAILABLE_MESSAGE))


def _judge(petition0, petition1):
    """Ask the Overseer about one pair and hand each side its verdict."""
    ui.say(ui.color(f"  Judging: {petition0.citizen}  vs  {petition1.citizen}  "
                    f"(the Overseer is thinking...)", ui.CYAN))
    started = time.monotonic()
    try:
        winner, rationale = overseer_client.ask_overseer(
            petition0.citizen, petition0.text, petition1.citizen, petition1.text)
    except overseer_client.OverseerError as err:
        stats.add("unavailable_verdicts")
        log.error("no verdict for %s vs %s: %s", petition0.citizen, petition1.citizen, err)
        ui.say(ui.color(f"  No verdict for {petition0.citizen} vs {petition1.citizen}: "
                        f"sending 0xF", ui.RED))
        petition0.deliver((protocol.RESULT_UNAVAILABLE, petition1.citizen, UNAVAILABLE_MESSAGE))
        petition1.deliver((protocol.RESULT_UNAVAILABLE, petition0.citizen, UNAVAILABLE_MESSAGE))
        return

    seconds = time.monotonic() - started
    stats.record_verdict(seconds)
    rationale = name_the_citizens(rationale, petition0.citizen, petition1.citizen)
    winner_name = (petition0, petition1)[winner].citizen
    ui.say(ui.color(f"  Verdict: {winner_name} eats tonight ({seconds:.1f}s)", ui.GREEN))

    result0 = protocol.RESULT_GRANTED if winner == 0 else protocol.RESULT_DENIED
    result1 = protocol.RESULT_GRANTED if winner == 1 else protocol.RESULT_DENIED
    petition0.deliver((result0, petition1.citizen, rationale))
    petition1.deliver((result1, petition0.citizen, rationale))


# ---------------------------------------------------------------------------
# Per-Terminal thread
# ---------------------------------------------------------------------------
def handle_terminal(conn, address, matchmaker):
    """Serve one Terminal: read its petition, wait for the verdict, send it, close."""
    who = f"{address[0]}:{address[1]}"
    try:
        conn.settimeout(PETITION_READ_TIMEOUT_SECONDS)
        try:
            citizen, text = protocol.read_petition(conn)
        except (protocol.ProtocolError, ConnectionError, OSError) as err:
            # socket.timeout is a subclass of OSError, so a silent Terminal lands here too.
            stats.add("bad_petitions")
            log.warning("dropped connection from %s: %s", who, err)
            return
        # An empty name could make the Overseer reject the whole pair, hurting the rival too.
        citizen = citizen.strip() or ANONYMOUS_NAME

        stats.add("terminals_served")
        ui.say(f"  Petition from {ui.color(citizen, ui.BOLD)} ({who}), "
               f"{len(text.encode('utf-8'))} bytes")
        petition = Petition(citizen, text, conn, address)
        matchmaker.add(petition)

        petition.ready.wait()           # sleeps until judge_pair() or the matchmaker wakes us
        if petition.verdict is None:    # the Terminal left while waiting
            return
        result, rival, rationale = petition.verdict
        try:
            conn.settimeout(VERDICT_SEND_TIMEOUT_SECONDS)
            conn.sendall(protocol.pack_verdict(result, rival, rationale))
        except OSError as err:
            log.warning("could not send verdict to %s (%s): %s", citizen, who, err)
    finally:
        close_quietly(conn)


def accept_loop(server_sock, matchmaker):
    """Accept thread: one new thread per connecting Terminal."""
    while True:
        try:
            conn, address = server_sock.accept()
        except OSError as err:
            log.error("accept failed: %s", err)
            time.sleep(ACCEPT_ERROR_PAUSE_SECONDS)
            continue
        threading.Thread(target=handle_terminal, args=(conn, address, matchmaker),
                         daemon=True, name=f"terminal-{address[0]}:{address[1]}").start()


# ---------------------------------------------------------------------------
# Offers and dashboard
# ---------------------------------------------------------------------------
def offer_loop(udp_sock, offer_packet, stop):
    """Offer thread: broadcast the offer now and then every OFFER_INTERVAL_SECONDS."""
    while True:
        try:
            udp_sock.sendto(offer_packet, (BROADCAST_ADDRESS, protocol.OFFER_UDP_PORT))
        except OSError as err:
            log.warning("could not send offer: %s", err)
        if stop.wait(OFFER_INTERVAL_SECONDS):    # sleeps; returns True only when stopping
            return


def dashboard_loop(matchmaker, stop):
    """Dashboard thread: print the statistics box periodically."""
    while not stop.wait(DASHBOARD_INTERVAL_SECONDS):
        ui.box("DEPOT DASHBOARD", stats.lines(matchmaker.waiting_count()), ui.BLUE)


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(description="Ration Depot (server)")
    parser.add_argument("--name", default=DEFAULT_DEPOT_NAME, help="name sent in the offer")
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT,
                        help="TCP port for petitions (0 = any free port)")
    parser.add_argument("--rival-wait", type=float, default=RIVAL_WAIT_SECONDS,
                        help=f"seconds before a fake rival (minimum {MIN_RIVAL_WAIT_SECONDS})")
    args = parser.parse_args()
    args.rival_wait = max(args.rival_wait, MIN_RIVAL_WAIT_SECONDS)
    return args


def open_sockets(tcp_port):
    """Create the TCP listening socket and the UDP broadcast socket."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # quick restarts
    server_sock.bind(("", tcp_port))
    server_sock.listen(LISTEN_BACKLOG)

    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)       # allowed to broadcast
    return server_sock, udp_sock


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s",
                        datefmt="%H:%M:%S")
    args = parse_args()
    ui.say(ui.color(ui.DEPOT_BANNER, ui.CYAN))

    try:
        server_sock, udp_sock = open_sockets(args.port)
    except OSError as err:
        ui.say(ui.color(f"Cannot open sockets: {err}", ui.RED))
        return 1
    tcp_port = server_sock.getsockname()[1]
    my_ip = get_local_ip()

    ui.say(ui.color(f"Depot started, listening on IP address {my_ip}", ui.BOLD, ui.GREEN))
    ui.say(f"  name: {args.name!r}   TCP port: {tcp_port}   fake rival after {args.rival_wait:.0f}s")
    if overseer_client.overseer_is_online():
        ui.say(ui.color("  Overseer is online.", ui.GREEN))
    else:
        ui.say(ui.color("  Warning: the Overseer did not answer /health. Starting anyway.", ui.YELLOW))

    stop = threading.Event()
    matchmaker = Matchmaker(args.rival_wait, load_worst_petition())
    offer_packet = protocol.pack_offer(tcp_port, args.name)
    threads = [
        threading.Thread(target=offer_loop, args=(udp_sock, offer_packet, stop), name="offers"),
        threading.Thread(target=accept_loop, args=(server_sock, matchmaker), name="accept"),
        threading.Thread(target=matchmaker.run, name="matchmaker"),
        threading.Thread(target=dashboard_loop, args=(matchmaker, stop), name="dashboard"),
    ]
    for thread in threads:
        thread.daemon = True        # they end when the main thread ends
        thread.start()
    ui.say("  Sending offers every second. Press Ctrl+C to stop.\n")

    try:
        stop.wait()                 # sleep until Ctrl+C
    except KeyboardInterrupt:
        stop.set()
        ui.say("")
        ui.box("DEPOT CLOSED - FINAL STATS", stats.lines(matchmaker.waiting_count()), ui.BLUE)
    finally:
        close_quietly(server_sock)
        close_quietly(udp_sock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
