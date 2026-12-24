# The Last Hackathon on Earth

Intro to Computer Networks 2026, team **Ack for cookies**.
Implements version 1.0 of the assignment specification.

Food is scarce, and an AI called the Overseer decides who eats. Citizens write
petitions in a **Terminal** (client). A **Depot** (server) pairs the petitions
two by two, asks the Overseer to judge each pair, and tells both sides who won
the ration.

Python 3.7 or newer, standard library only: there is nothing to install.

## Team

| Member | Owns |
|---|---|
| Reef | `protocol.py`, `overseer_client.py` and their tests |
| Mika | `depot.py`, the Depot dashboard, `tools/` |
| Yuval | `terminal.py`, `ui.py`, the petition files |

We start from an up-to-date `main`, work on a branch per component, and make small
commits with clear messages. A teammate reviews every change before it is merged.

## Quick start

Run everything from the project folder, each program in its own window.

**1. Start a Depot:**

```
python3 depot.py
```

```
Depot started, listening on IP address <depot-ip>
  name: 'Ack for cookies'   TCP port: 39703   fake rival after 30s
  Overseer is online.
  Sending offers every second. Press Ctrl+C to stop.
```

**2. Start a Terminal:**

```
python3 terminal.py
```

Type a citizen name, then a one-line petition. The Terminal finds a Depot by
itself; there is no address to enter. On the lab network it takes the first valid
offer it hears, which may come from another team's Depot.

**3. Start a second Terminal** the same way, and send its petition less than 30
seconds after the first one. The two become rivals, and each window shows its
verdict:

```
Received offer from Depot Ack for cookies at <depot-ip> (TCP port 39703)
Your rival was: Boris   (verdict took 3.0s)
| RATION GRANTED                                                       |
```

A petition with no rival after 30 seconds is judged against a fake one, so a
single Terminal also gets a verdict. Stop any program with Ctrl+C.

> The Overseer can only be reached from a workspace on the lab network: connect to
> BGU-wifi or the BGU VPN, open your personal workspace, and run everything there.
> Anywhere else everything still runs, but each verdict is `OVERSEER UNAVAILABLE` (`0xF`).
> It arrives after 15 seconds to two minutes of retries, depending on the network.

## Using the Terminal

Instead of a new petition, you can type a shortcut:

| Shortcut | Sends |
|---|---|
| `/best` | The text of `best-petition.txt` |
| `/last` | Your previous petition |
| `/win` | Your most recent petition that won |

- A petition is limited to 1024 **bytes** of UTF-8. A Hebrew letter takes 2 bytes,
  so that is about 512 Hebrew letters.
- A name is limited to 32 bytes. A longer name is cut, and the Terminal tells you.
- Past petitions are kept in `petition_history.json`. Do not commit it.
- After each verdict the Terminal shows its statistics and asks for the next petition.

## Depot options

```
python3 depot.py --name "My Depot" --port 5555 --rival-wait 60
```

| Option | Default | Meaning |
|---|---|---|
| `--name` | `Ack for cookies` | Name sent in the offer, up to 32 bytes |
| `--port` | `0` | TCP port for petitions. `0` lets the system choose a free one |
| `--rival-wait` | `30` | Seconds a petition waits for a real rival. Never less than 30. Keep it under 180, because a Terminal gives up after 300 seconds |

The Depot prints a dashboard with its statistics every 30 seconds, and once more
when it stops.

## How it works

```
Terminal                          Depot                           Overseer
   |  <-- offer (UDP broadcast) --  |                                 |
   |  --- petition (TCP) -------->  |                                 |
   |                                |  waits for a second petition    |
   |                                |  --- both petitions (HTTP) -->  |
   |                                |  <-- winner and rationale ----  |
   |  <-- verdict (TCP) ----------  |                                 |
```

- The Depot uses one thread per Terminal and one per pair, so a slow Overseer never
  blocks the offers, new Terminals or other pairs.
- The Overseer client retries with growing pauses, respects `Retry-After`, and gives
  up after about two minutes. Both Terminals then receive `0xF` and are not left waiting.
- If a Depot fails, the Terminal ignores it for 15 seconds and looks for another one,
  keeping the same petition.

## Protocol

All numbers are big-endian, all text is UTF-8, and every packet starts with the
magic cookie `0xabcddcba`. A packet with a wrong cookie or type is rejected.

| Packet | Direction | Fields after cookie (4) and type (1) | Size in bytes |
|---|---|---|---|
| Offer, type `0x2` | Depot to Terminals, UDP broadcast to port 13137, every second | TCP port (2), Depot name (32) | 39 |
| Petition, type `0x3` | Terminal to Depot, TCP | citizen name (32), length (2), text | 39 + 1..1024 |
| Verdict, type `0x4` | Depot to each Terminal, TCP | result (1), rival name (32), length (2), rationale | 40 + length |

| Verdict result | Meaning |
|---|---|
| `0x1` | Granted |
| `0x0` | Denied |
| `0xF` | Overseer unavailable |

Names are padded with `0x00` to 32 bytes, or cut without splitting a character.
TCP is a stream, so both sides read each field with `recv_exact`.

## Tests and tools

Unit tests for the protocol and the Overseer client. They work anywhere, because
they use a fake Overseer:

```
python3 -m unittest
```

See every packet on the offer port, and why a bad one is rejected:

```
python3 tools/listen_offers.py
```

Check the real Overseer, from the lab only:

```
python3 overseer_client.py                   # /health and one real verdict
python3 overseer_client.py --rate-limit 15   # also see how it refuses; may block you for a while
```

## Troubleshooting

| Problem | What to check |
|---|---|
| The Terminal keeps listening for offers | Is a Depot running on the same network? Run `python3 tools/listen_offers.py`. If it shows nothing, a firewall may be blocking UDP port 13137 |
| The offer arrives, but the connection fails | A firewall may be blocking the Depot's TCP port. Choose a fixed one with `--port` and allow it |
| Two Terminals both got a fake rival | They were more than 30 seconds apart, or joined different Depots. Compare the Depot names they printed |
| Every verdict is `OVERSEER UNAVAILABLE` | Are you on the lab network? Run `python3 overseer_client.py` |
| `Address already in use` when starting a Depot | Another program uses that port. Choose another one, or leave out `--port` |

## Files

| File | Purpose |
|---|---|
| `depot.py` | Server: offers, waiting list, pairing, fake rival, verdicts, dashboard |
| `terminal.py` | Client: find a Depot, send a petition, show the verdict and statistics |
| `protocol.py` | Packet formats and exact TCP reads (`recv_exact`), shared by both sides |
| `overseer_client.py` | HTTP calls to the Overseer: timeouts, retries, `Retry-After`, statistics |
| `ui.py` | Colors, boxes and effects. No network code here |
| `test_protocol.py`, `test_overseer_client.py` | Unit tests |
| `tools/listen_offers.py` | Prints every packet on the offer port, valid or not |
| `tools/feed.py` | Sends one petition, or a broken one, to a Depot |
| `best-petition.txt`, `worst-petition.txt` | Tournament petitions, up to 1024 characters each. The Depot uses the worst one for its fake rival |
