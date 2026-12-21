# The Last Hackathon on Earth

Intro to Computer Networks 2026. A Terminal (client) and a Depot (server) that
hand out rations according to the Overseer's verdicts.
Python 3, standard library only.

## Files

| File | Purpose | Branch |
|---|---|---|
| `protocol.py` | Packet formats and exact TCP reads, shared by both sides | `feature/protocol` |
| `overseer_client.py` | HTTP calls to the Overseer, with error handling | `feature/overseer-client` |
| `depot.py` | Server: offers, waiting list, pairing, verdicts | `feature/depot` |
| `terminal.py` | Client: find a Depot, send a petition, show the verdict | `feature/terminal` |
| `ui.py` | Colors, boxes and effects. No network code here | `feature/terminal` |
| `best-petition.txt`, `worst-petition.txt` | Tournament petitions, up to 1024 characters each | |

## Run

    python3 depot.py
    python3 terminal.py

The Overseer can only be reached from a workspace on the lab network.

## Workflow

1. Start from an up-to-date `main` and work on your component's branch.
2. Make small commits with clear messages.
3. Merge to `main` once the component works and a teammate has reviewed it.
