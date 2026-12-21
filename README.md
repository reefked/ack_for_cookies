# The Last Hackathon on Earth

Intro to Computer Networks 2026. A Terminal (client) and a Depot (server) that
hand out rations according to the Overseer's verdicts.
Python 3, standard library only.

## Team

| Member | Owns |
|---|---|
| Reef | `protocol.py`, `overseer_client.py` and their tests |
| Mika | `depot.py`, the Depot dashboard, `tools/` |
| Yuval | `terminal.py`, `ui.py`, the petition files |

Every member reviews the others' code before it is merged to `main`.

## Files

| File | Purpose |
|---|---|
| `protocol.py` | Packet formats and exact TCP reads (`recv_exact`), shared by both sides |
| `overseer_client.py` | HTTP calls to the Overseer: timeouts, retries, `Retry-After`, statistics |
| `depot.py` | Server: offers, waiting list, pairing, fake rival, verdicts, dashboard |
| `terminal.py` | Client: find a Depot, send a petition, show the verdict and statistics |
| `ui.py` | Colors, boxes and effects. No network code here |
| `test_protocol.py`, `test_overseer_client.py` | Unit tests |
| `tools/listen_offers.py` | Prints every packet on the offer port, valid or not |
| `tools/feed.py` | Sends one petition (or a broken one) to a Depot, without typing |
| `best-petition.txt`, `worst-petition.txt` | Tournament petitions, up to 1024 characters each. The Depot uses the worst one for its fake rival |

## Run

Start a Depot, then one or more Terminals, each in its own window:

    python3 depot.py [--name "Ack for cookies"] [--port 0] [--rival-wait 30]
    python3 terminal.py

- `--port 0` (the default) lets the system choose a free TCP port; the port is sent in the offer.
- `--rival-wait` is how long a petition waits for a real rival before the Depot
  invents a fake one. It is never less than 30 seconds.
- Two Terminals can run on the same machine (the offer socket uses `SO_REUSEPORT`).
  Start them less than 30 seconds apart to make a real pair.
- The Terminal keeps its past petitions in `petition_history.json`. Do not commit it.

The Overseer can only be reached from a workspace on the lab network. Anywhere
else the Depot answers every pair with result `0xF` (Overseer unavailable),
after about two minutes of retries.

## Check and test

    python3 -m unittest                          # all unit tests
    python3 overseer_client.py                   # lab only: /health and one real verdict
    python3 overseer_client.py --rate-limit 15   # lab only, once: how the Overseer refuses
    python3 tools/listen_offers.py               # see the offers on the network

## Protocol

All numbers are big-endian, all text is UTF-8, and every packet starts with the
magic cookie `0xabcddcba`. A packet with a wrong cookie or type is rejected.

| Packet | Direction | Fields after cookie and type | Size |
|---|---|---|---|
| Offer, type `0x2` | Depot to Terminals, UDP broadcast to port 13137, every second | TCP port (2), Depot name (32) | 39 bytes |
| Petition, type `0x3` | Terminal to Depot, TCP | citizen name (32), length (2), text | 39 + 1..1024 bytes |
| Verdict, type `0x4` | Depot to each Terminal, TCP | result (1): `0x1` granted, `0x0` denied, `0xF` unavailable; rival name (32), length (2), rationale | 40 + length |

Names are padded with `0x00` to 32 bytes, or cut without splitting a character.
TCP is a stream, so both sides read each field with `recv_exact`.

## Workflow

1. Start from an up-to-date `main` and work on your component's branch.
2. Make small commits with clear messages.
3. Merge to `main` once the component works and a teammate has reviewed it.
