"""HTTP client for the Overseer. Only the Depot uses this module.

ask_overseer() never hangs: within about OVERALL_DEADLINE_SECONDS it either
returns a verdict or raises OverseerError, so the Depot can always answer its
Terminals (with result 0xF when there is no verdict).
"""

import argparse
import email.utils
import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request

OVERSEER_BASE_URL = "http://172.30.0.1:8000"
HEALTH_URL = OVERSEER_BASE_URL + "/health"
ADJUDICATE_URL = OVERSEER_BASE_URL + "/adjudicate"

REQUEST_TIMEOUT_SECONDS = 45    # one request; the Overseer thinks for several seconds
OVERALL_DEADLINE_SECONDS = 120  # all attempts and waits of one ask_overseer() call
MAX_ATTEMPTS = 4
FIRST_RETRY_DELAY_SECONDS = 2   # doubles after each failure: 2, 4, 8
HEALTH_TIMEOUT_SECONDS = 5
MAX_CITIZEN_CHARS = 32          # the Overseer's limit on a citizen name

HTTP_OK = 200
HTTP_TOO_MANY_REQUESTS = 429
HTTP_FIRST_SERVER_ERROR = 500

log = logging.getLogger(__name__)


class OverseerError(Exception):
    """No valid verdict could be obtained. The Depot should send result 0xF."""


class _RetryableError(Exception):
    """One attempt failed in a way that a later attempt might fix."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after  # seconds the Overseer asked us to wait, or None


# Every Depot thread shares one rate limit. When the Overseer answers one thread
# with Retry-After, all threads must wait, so the time is shared and a lock
# protects it. time.monotonic() is used because it never jumps when the
# system clock is changed.
_blocked_until_lock = threading.Lock()
_blocked_until = 0.0


def _block_all_requests_for(seconds):
    """Make every thread wait at least this many seconds before its next request."""
    global _blocked_until
    with _blocked_until_lock:
        _blocked_until = max(_blocked_until, time.monotonic() + seconds)


def _seconds_until_unblocked():
    """Return how long the shared Retry-After still asks us to wait (0 if not at all)."""
    with _blocked_until_lock:
        return max(0.0, _blocked_until - time.monotonic())


def _sleep_unless_past(deadline, seconds):
    """Sleep and return True, or return False at once if waking would be past the deadline."""
    if time.monotonic() + seconds >= deadline:
        return False
    time.sleep(seconds)  # a blocking sleep, not busy-waiting
    return True


def parse_retry_after(value):
    """Return the wait in seconds that a Retry-After header asks for, or None.

    The header holds either a whole number of seconds ("5") or an HTTP date.
    """
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:  # older Python versions return None instead of raising
        return None
    return max(0.0, when.timestamp() - time.time())


def _error_message(error):
    """Return the "error" text from an HTTP error's JSON body, or the status reason."""
    try:
        return str(json.loads(error.read())["error"])
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return str(error.reason)


def _parse_verdict(raw):
    """Check the body of a 200 answer and return (winner, rationale)."""
    try:
        verdict = json.loads(raw)
        winner, rationale = verdict["winner"], verdict["rationale"]
    except (ValueError, KeyError, TypeError) as error:
        raise _RetryableError(f"malformed answer: {error!r}") from error
    # bool is a subclass of int, so true would otherwise pass as winner 1.
    if isinstance(winner, bool) or winner not in (0, 1) or not isinstance(rationale, str):
        raise _RetryableError(f"invalid verdict {verdict!r}")
    return int(winner), rationale


def _request_body(citizen0, petition0, citizen1, petition1):
    """Build the JSON body of POST /adjudicate, as UTF-8 bytes."""
    return json.dumps({"petitions": [
        {"citizen": citizen0[:MAX_CITIZEN_CHARS], "text": petition0},
        {"citizen": citizen1[:MAX_CITIZEN_CHARS], "text": petition1},
    ]}).encode("utf-8")


def _post_once(body, timeout):
    """Send one POST /adjudicate and return (winner, rationale).

    Raises _RetryableError if another attempt might help, OverseerError if not.
    """
    request = urllib.request.Request(
        ADJUDICATE_URL, data=body, method="POST",
        headers={"Content-Type": "application/json"})
    try:
        # The timeout limits each blocking step: connecting and every read.
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as error:
        # urlopen raises HTTPError for every status from 400 up. It must be
        # caught before OSError, because it is a subclass of URLError and OSError.
        retry_after = parse_retry_after(error.headers.get("Retry-After"))
        message = f"HTTP {error.code}: {_error_message(error)}"
        if (error.code == HTTP_TOO_MANY_REQUESTS or error.code >= HTTP_FIRST_SERVER_ERROR
                or retry_after is not None):
            raise _RetryableError(message, retry_after) from error
        # Any other 4xx means our request is wrong; sending it again will not help.
        raise OverseerError(message) from error
    except (OSError, http.client.HTTPException) as error:
        # OSError covers URLError (Overseer down or restarting), refused or reset
        # connections and timeouts. HTTPException covers a reply cut off midway.
        raise _RetryableError(f"cannot reach the Overseer: {error!r}") from error
    if status != HTTP_OK:
        raise _RetryableError(f"unexpected HTTP status {status}")
    return _parse_verdict(raw)


def ask_overseer(citizen0, petition0, citizen1, petition1):
    """Ask the Overseer which of two petitions wins.

    Returns (winner, rationale), where winner is 0 or 1: the position of the
    winning petition. Retries when the Overseer is down, slow, failing or
    rate-limited. Raises OverseerError if there is still no valid verdict,
    after at most MAX_ATTEMPTS attempts and about OVERALL_DEADLINE_SECONDS.
    """
    body = _request_body(citizen0, petition0, citizen1, petition1)
    deadline = time.monotonic() + OVERALL_DEADLINE_SECONDS
    delay = FIRST_RETRY_DELAY_SECONDS
    last_error = "the deadline passed before the first attempt"
    attempts_made = 0

    while attempts_made < MAX_ATTEMPTS:
        # Respect a Retry-After that any thread received, but never wait past the deadline.
        if not _sleep_unless_past(deadline, _seconds_until_unblocked()):
            break
        attempts_made += 1
        timeout = min(REQUEST_TIMEOUT_SECONDS, deadline - time.monotonic())
        try:
            return _post_once(body, timeout)
        except _RetryableError as error:
            last_error = str(error)
            log.warning("Overseer attempt %d of %d failed: %s",
                        attempts_made, MAX_ATTEMPTS, last_error)
            if attempts_made == MAX_ATTEMPTS:
                break
            if error.retry_after is not None:
                # The Overseer said how long to wait: the next loop waits that long.
                _block_all_requests_for(error.retry_after)
            elif _sleep_unless_past(deadline, delay):
                delay *= 2  # exponential backoff, so a restarting Overseer is not flooded
            else:
                break

    raise OverseerError(f"no verdict after {attempts_made} attempt(s): {last_error}")


def overseer_is_online():
    """Return True if GET /health answers {"status": "online"} in time."""
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=HEALTH_TIMEOUT_SECONDS) as response:
            return json.loads(response.read()).get("status") == "online"
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------------------
# Lab check. Run in the lab workspace:   python3 overseer_client.py
# It tests this module against the real Overseer, without a Depot.
# ---------------------------------------------------------------------------
SAMPLE_PETITIONS = (("Ada", "I repaired relay 12 in Sector 7 last night."),
                    ("Boris", "Give me food now."))


def _check_health():
    """Print whether GET /health answers, and how long it took. Returns True if online."""
    start = time.monotonic()
    online = overseer_is_online()
    state = "online" if online else "NOT reachable"
    print(f"GET /health: {state} ({time.monotonic() - start:.1f}s)")
    return online


def _check_verdict():
    """Ask for one real verdict through ask_overseer() and print it with its timing."""
    (name0, text0), (name1, text1) = SAMPLE_PETITIONS
    start = time.monotonic()
    try:
        winner, rationale = ask_overseer(name0, text0, name1, text1)
    except OverseerError as error:
        print(f"POST /adjudicate failed after {time.monotonic() - start:.1f}s: {error}")
        return
    print(f"POST /adjudicate: winner is petition {winner} ({time.monotonic() - start:.1f}s)")
    print(f"Rationale: {rationale}")


def _probe_rate_limit(max_requests):
    """Send raw requests, without retries, until the Overseer refuses one.

    Prints the refusal's status, headers and body, to see what the Overseer
    really sends (for example 429 with Retry-After).
    """
    body = _request_body(*SAMPLE_PETITIONS[0], *SAMPLE_PETITIONS[1])
    for number in range(1, max_requests + 1):
        request = urllib.request.Request(
            ADJUDICATE_URL, data=body, method="POST",
            headers={"Content-Type": "application/json"})
        start = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                response.read()
                print(f"request {number}: HTTP {response.status} "
                      f"({time.monotonic() - start:.1f}s)")
        except urllib.error.HTTPError as error:
            print(f"request {number}: HTTP {error.code} {error.reason} "
                  f"({time.monotonic() - start:.1f}s)")
            for name, value in error.headers.items():
                print(f"  {name}: {value}")
            print(f"  body: {error.read()[:500]!r}")
            return
        except (OSError, http.client.HTTPException) as error:
            print(f"request {number}: failed: {error!r}")
            return
    print(f"The Overseer accepted all {max_requests} requests.")


def _lab_check():
    """Command line: check /health and one verdict; optionally probe the rate limit."""
    parser = argparse.ArgumentParser(description="Check the Overseer from the lab workspace.")
    parser.add_argument(
        "--rate-limit", type=int, metavar="N",
        help="also send up to N quick requests to see how the Overseer refuses them "
             "(this may block your workspace for a while)")
    args = parser.parse_args()
    # Show ask_overseer()'s warnings about failed attempts on the screen.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        datefmt="%H:%M:%S")
    print(f"Overseer at {OVERSEER_BASE_URL}")
    if _check_health():
        _check_verdict()
    if args.rate_limit:
        _probe_rate_limit(args.rate_limit)


if __name__ == "__main__":
    _lab_check()
