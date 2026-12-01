"""Read-only view of CF1, filtered consensus (docs/MEME.md section 24), for the Memecoins tab's card.

Reads C:\\Trading\\research\\cf1\\ (CF1_HOME): signals.jsonl, closes.jsonl, state.json and any look-N.json. No network,
no write. The figures come from research/copy/cf1.py's own summary(), so the card and `cf1.py status` agree.
"""
import json
import os
import time
from pathlib import Path

from . import memeseasons

HOME = Path(os.environ.get("CF1_HOME", r"C:\Trading\research\cf1"))
STALE_S = 120                    # the process saves a heartbeat every 10 s


def _rows(path):
    out = []
    for ln in memeseasons.read_shared(path).splitlines():
        try:
            r = json.loads(ln.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def _json(path):
    try:
        v = json.loads(memeseasons.read_shared(path).decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return v if isinstance(v, dict) else {}


def view(home=None, now=None):
    """What /api/meme/cf1 returns: the readout, the process state and the looks taken. Never a wallet address."""
    from research.copy import cf1 as CF
    home = Path(home or HOME)
    now = time.time() if now is None else now
    st = _json(home / CF.STATE)
    beat = st.get("heartbeat")
    out = CF.summary(_rows(home / CF.SIGNALS), _rows(home / CF.CLOSES))
    out.update(start=st.get("start"), heartbeat=beat, running=bool(beat and now - beat < STALE_S),
               telegram=(home / CF.TG_ON).exists(),
               looks=[{"n": n, "pass": _json(home / ("look-%d.json" % n)).get("pass")} for n in CF.LOOKS
                      if (home / ("look-%d.json" % n)).exists()],
               rules={"n": CF.CONSENSUS_N, "min_age_min": CF.MIN_AGE_S / 60, "min_liq": CF.MIN_LIQ, "stop": CF.STOP * 100,
                      "target": CF.TARGET * 100, "hold_min": CF.HOLD_S / 60, "size": CF.SIZE})
    return out
