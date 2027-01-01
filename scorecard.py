#!/usr/bin/env python3
"""Morning odds scorecard: log today's Dec 31 / Jun 30 numbers and score them when a deadline resolves.

  python3 scorecard.py log       append/overwrite today's ET entry from data files;
                                 also backfills missing past morning readings from git
  python3 scorecard.py score     resolve deadlines if possible and write Brier scores

Re-running log on the same day overwrites that day's live (non-backfill) entry, so a late
morning run is safe. Backfilled rows are only refreshed by another backfill, never by a
same-day live log for a past date.
"""
from __future__ import annotations
import json, os, re, subprocess, sys, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PATH = DATA / "scorecard.json"
DEC31 = "2026-12-31"
JUN30 = "2027-06-30"
DEADLINES = (DEC31, JUN30)
KEY = {DEC31: "dec31", JUN30: "jun30"}

def now_et():
    return dt.datetime.now(ET)

def today_et():
    return now_et().date()

def load_json(p, default=None):
    if not Path(p).exists():
        return default
    return json.loads(Path(p).read_text())

def save_scorecard(sc):
    PATH.write_text(json.dumps(sc, indent=1) + "\n")

def empty():
    return {
        "_doc": "Daily morning odds of a merger letter by Dec 31, 2026 and by Jun 30, 2027, from the rules model, the markets composite, and the blended headline. score writes Brier scores once a deadline resolves (after the date, or earlier if a merger letter/agreement is announced). A manual resolved.outcome of true or false overrides auto-detection.",
        "resolved": {
            DEC31: {"outcome": None, "as_of": None, "source": None},
            JUN30: {"outcome": None, "as_of": None, "source": None},
        },
        "scores": {},
        "entries": [],
    }

def headline_from_model(m):
    pp = (m or {}).get("pp") or {}
    h = pp.get("headline")
    if not isinstance(h, dict) or "blend" not in h:
        return None
    near = h.get("near")
    if not isinstance(near, dict) or "blend" not in near:
        return None
    def side(block):
        return {
            "rules": round(float(block["rules"]), 6),
            "markets": round(float(block["market"]), 6),
            "blend": round(float(block["blend"]), 6),
        }
    return {
        "as_of": m.get("generated"),
        "dec31": side(near),
        "jun30": side(h),
    }

def read_current():
    m = load_json(DATA / "model.json")
    h = headline_from_model(m)
    if not h:
        raise SystemExit("model.json has no Dec 31 / Jun 30 headline (pp.headline.near)")
    return h

def upsert(entries, row, overwrite_live=True, overwrite_backfill=False):
    date = row["date"]
    for i, e in enumerate(entries):
        if e["date"] == date:
            if e.get("backfilled") and not overwrite_backfill and not (overwrite_live and not row.get("backfilled")):
                # live today's log may replace a backfill for the same day; otherwise leave backfill
                if not (overwrite_live and not row.get("backfilled")):
                    return "kept"
            if e.get("backfilled") and row.get("backfilled") and not overwrite_backfill:
                return "kept"
            # live log overwrites that day's live or backfilled entry
            if row.get("backfilled") and not e.get("backfilled") and not overwrite_backfill:
                return "kept"
            entries[i] = row
            return "updated"
    entries.append(row)
    entries.sort(key=lambda e: e["date"])
    return "added"

def log_today(sc):
    h = read_current()
    row = {
        "date": str(today_et()),
        "as_of": h["as_of"],
        "backfilled": False,
        "dec31": h["dec31"] if str(today_et()) <= DEC31 else None,
        "jun30": h["jun30"] if str(today_et()) <= JUN30 else None,
        "source": "data/model.json",
    }
    action = upsert(sc["entries"], row, overwrite_live=True, overwrite_backfill=True)
    return action, row


def backfill(sc):
    """Pull one morning snapshot per ET date from git history of data/model.json, starting when Dec 31 headline exists."""
    env = os.environ.copy()
    env["TZ"] = "America/New_York"
    try:
        log = subprocess.check_output(
            ["git", "-C", str(ROOT), "log", "--format=%H\t%ad\t%s",
             "--date=format-local:%Y-%m-%d %H:%M", "--", "data/model.json"],
            text=True, env=env, stderr=subprocess.PIPE,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        err = e.stderr.decode() if isinstance(getattr(e, "stderr", None), bytes) else (getattr(e, "stderr", None) or e)
        print("backfill skipped: git history not available (%s)" % err)
        return 0, 0

    # oldest first so the first morning snapshot of a day wins
    lines = [ln for ln in log.splitlines() if ln.strip()]
    lines.reverse()
    picked = {}  # date -> row
    for ln in lines:
        parts = ln.split("\t", 2)
        if len(parts) < 3:
            continue
        sha, when, msg = parts
        try:
            raw = subprocess.check_output(["git", "-C", str(ROOT), "show", f"{sha}:data/model.json"], stderr=subprocess.DEVNULL)
            m = json.loads(raw)
        except Exception:
            continue
        h = headline_from_model(m)
        if not h:
            continue
        gen = h["as_of"] or ""
        # generated: "2026-12-02 08:31 ET"
        gm = re.match(r"(\d{4}-\d{2}-\d{2})(?: (\d{2}):(\d{2}))?", gen)
        if gm:
            date, hh, mm = gm.group(1), int(gm.group(2) or 12), int(gm.group(3) or 0)
        else:
            date, hh, mm = when[:10], int(when[11:13] or 12), 0
        morning_run = m.get("morning_run") or ""
        is_review = msg.startswith("Morning review")
        is_data_am = msg.startswith("Data update") and hh < 13
        is_morning_window = (morning_run == date or is_review or is_data_am) and hh < 13
        if not is_morning_window:
            continue
        # weekdays only (morning routine is weekdays); still keep a Monday-dated Sunday-night run if morning_run says so — no, skip weekends unless it's a Morning review
        d = dt.date.fromisoformat(date)
        if d.weekday() >= 5 and not is_review:
            continue
        if date in picked:
            continue
        picked[date] = {
            "date": date,
            "as_of": h["as_of"],
            "backfilled": True,
            "dec31": h["dec31"],
            "jun30": h["jun30"],
            "source": "git %s %s" % (sha[:7], msg.split(":")[0][:80]),
        }

    added = updated = 0
    today = str(today_et())
    for date, row in sorted(picked.items()):
        if date == today:
            continue  # today's live log owns this date
        action = upsert(sc["entries"], row, overwrite_live=False, overwrite_backfill=True)
        if action == "added":
            added += 1
        elif action == "updated":
            updated += 1
    return added, updated

def letter_announced(state):
    """True only if the state machine is in a merger letter/agreement state whose evidence is not termination wording."""
    if not state:
        return False
    if state.get("state") != "letter":
        return False   # terminated (talks ended), pre, meeting_only: never a YES
    import statecheck
    ev = state.get("evidence") or {}
    return not statecheck.TERMINATED_RE.search(ev.get("evidence") or "") or bool(statecheck.RESTART_RE.search(ev.get("evidence") or ""))

def resolve_deadline(deadline, sc, today, state):
    manual = (sc.get("resolved") or {}).get(deadline) or {}
    if isinstance(manual.get("outcome"), bool):
        return {
            "outcome": manual["outcome"],
            "as_of": manual.get("as_of") or str(today),
            "source": manual.get("source") or "manual resolved field",
        }
    # Early yes: letter/agreement announced on or before the deadline
    if letter_announced(state):
        changed = state.get("changed") or str(today)
        if changed <= deadline:
            ev = (state.get("evidence") or {})
            src = ev.get("form") or ev.get("url") or "state.json state=letter"
            return {"outcome": True, "as_of": changed, "source": "filing: %s" % src}
    # After the deadline, still no letter -> no
    if str(today) > deadline and not letter_announced(state):
        return {"outcome": False, "as_of": str(today), "source": "deadline passed with no letter in state.json"}
    return None

def brier(entries, key, outcome, deadline=None):
    # only readings taken on or before the deadline count (after it, model.json no longer has that deadline)
    xs = [e[key] for e in entries if key in e and isinstance(e[key], dict) and "blend" in e[key]
          and (deadline is None or e.get("date", "") <= deadline)]
    if not xs:
        return None
    y = 1.0 if outcome else 0.0
    def mean(field):
        return round(sum((row[field] - y) ** 2 for row in xs) / len(xs), 6)
    return {
        "n": len(xs),
        "rules": mean("rules"),
        "markets": mean("markets"),
        "blend": mean("blend"),
    }

def score(sc):
    today = today_et()
    state = load_json(DATA / "state.json", {})
    scores = {}
    for d in DEADLINES:
        res = resolve_deadline(d, sc, today, state)
        # persist auto resolution into resolved (do not clobber a manual bool)
        if res and not isinstance(((sc.get("resolved") or {}).get(d) or {}).get("outcome"), bool):
            sc.setdefault("resolved", {})[d] = {"outcome": res["outcome"], "as_of": res["as_of"], "source": res["source"]}
        if not res:
            scores[d] = {"outcome": None, "brier": None}
            continue
        scores[d] = {
            "outcome": res["outcome"],
            "resolved_as_of": res["as_of"],
            "source": res["source"],
            "brier": brier(sc["entries"], KEY[d], res["outcome"], d),
        }
    sc["scores"] = scores
    return scores

def load_or_init():
    sc = load_json(PATH)
    if not sc:
        sc = empty()
    sc.setdefault("resolved", empty()["resolved"])
    sc.setdefault("scores", {})
    sc.setdefault("entries", [])
    return sc

def main(argv):
    if len(argv) < 2 or argv[1] not in ("log", "score"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    sc = load_or_init()
    cmd = argv[1]
    if cmd == "log":
        a, u = backfill(sc)
        action, row = log_today(sc)
        save_scorecard(sc)
        print("backfill: %d added, %d updated; today %s %s (as_of %s, %d entries)" % (
            a, u, action, row["date"], row["as_of"], len(sc["entries"])))
        return 0
    scores = score(sc)
    save_scorecard(sc)
    for d, s in scores.items():
        if s["outcome"] is None:
            print("%s: not resolved yet" % d)
        else:
            b = s["brier"] or {}
            print("%s: outcome=%s (n=%s) Brier rules=%s markets=%s blend=%s [%s]" % (
                d, s["outcome"], b.get("n"), b.get("rules"), b.get("markets"), b.get("blend"), s["source"]))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv))
