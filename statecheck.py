"""Shared (stdlib-only) state machine check used by update.py and watch.py.
Reads recent Tesla/SpaceX EDGAR filings since state.since and moves:
  pre -> meeting_only : TSLA meeting filing (DEF/PRE 14A, or 8-K 5.08/8.01 announcing the annual meeting) with no merger language
  pre/meeting_only -> letter : any TSLA or SPCX filing with Tesla-SpaceX merger/committee language
  any -> terminated : a filing saying the merger discussions were terminated / the committee dissolved (Dec 7, 2026 8-Ks)
  terminated -> letter : only a filing dated AFTER the termination with merger language that is not itself a termination
                         (or that says discussions resumed). A termination filing is never a letter.
"""
import json, re, html, urllib.request
from pathlib import Path
D = Path(__file__).parent / "data"
UA = "merger-dashboard state check (contact: dashboard@example.com)"
CIKS = {"TSLA": "0001318605", "SPCX": "0001181412"}
FORMS = {"DEF 14A", "PRE 14A", "DEFA14A", "DEFM14A", "PREM14A", "8-K", "8-K/A", "S-4", "S-4/A", "425", "SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A", "SC TO-T", "SC 14D9"}
SKIP_ONLY_ITEMS = {"2.02", "9.01", "5.02", "7.01"}   # 8-Ks with only these items aren't checked (earnings, exhibits, officer changes, Reg FD)
OTHER = {"TSLA": r"space\s*x|space exploration technologies|spcx", "SPCX": r"tesla"}
MERGER_RE = r"(merger|business combination|combination agreement|acquisition proposal|proposal to acquire|special committee|exchange ratio|tender offer)"
# Termination wording (Dec 7, 2026 8-K: "the companies have terminated discussions regarding a potential business combination,
# the Tesla Special Committee has been dissolved"). Restart wording wins, so a later "resumed discussions" filing still counts as a restart.
TERMINATED_RE = re.compile(r"(terminated (all |any |the )?(discussions|negotiations|talks)|(discussions|negotiations|talks)[^.]{0,60}(have been |were |was |are )?terminated|special committees?[^.]{0,80}(has|have|had) been dissolved|(unable|failed|not able) to reach (an )?agreement|no longer (pursuing|exploring|negotiating))", re.I)
RESTART_RE = re.compile(r"((resum|re-?start|re-?open|renew)\w*[^.]{0,60}(discussions|negotiations|talks)|entered into (a|an) [^.]{0,60}(merger|business combination) agreement|definitive (merger |business combination )?agreement)", re.I)
MEETING_RE = re.compile(r"(20\d\d annual meeting of (stock|share)holders|annual meeting of (stock|share)holders (will be|to be) held|designated .{0,60} as the date of)", re.I)

def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
        return r.read().decode("utf-8", "ignore")

def _text(url):
    t = html.unescape(re.sub(r"<[^>]+>", " ", _get(url)))
    return re.sub(r"\s+", " ", t)

# Boilerplate that mentions SpaceX next to an unrelated "merger" (e.g. Musk's proxy bio: "merger of X and xAI",
# xAI Holdings becoming a SpaceX subsidiary) is not a Tesla-SpaceX deal; drop those sentences before matching.
BENIGN_RE = re.compile(r"[^.]*(x\.?ai|solarcity|paypal|zip2|boring company|neuralink|twitter)[^.]*\.", re.I)

def classify(co, form, text):
    text = BENIGN_RE.sub(" ", text)
    near = re.search(rf"({OTHER[co]}).{{0,250}}{MERGER_RE}|{MERGER_RE}.{{0,250}}({OTHER[co]})", text, re.I)
    if near and TERMINATED_RE.search(text) and not RESTART_RE.search(text):
        return "terminated", (TERMINATED_RE.search(text).group(0)[:200])
    if near or form in ("S-4", "S-4/A", "425", "DEFM14A", "PREM14A"):
        return "letter", (near.group(0)[:200] if near else form)
    if co == "TSLA" and MEETING_RE.search(text):
        return "meeting_only", MEETING_RE.search(text).group(0)[:200]
    return None, None

ORDER = {"pre": 0, "meeting_only": 1, "letter": 2}

def apply_hits(state, hits):
    """Pure transition rule. Hits are applied oldest first.
    terminated: from any state, only if filed after the current state's change date (or any date from pre/meeting_only).
    letter / meeting_only: normal upward move; out of terminated only to letter, and only for a filing dated after the termination."""
    for h in sorted(hits, key=lambda h: (h["date"], h["to"] != "terminated")):
        cur = state["state"]
        if h["to"] == "terminated":
            ok = cur != "terminated" and (cur in ("pre", "meeting_only") or h["date"] > state.get("changed", ""))
        elif cur == "terminated":
            ok = h["to"] == "letter" and h["date"] > state.get("changed", "")
        else:
            ok = ORDER[h["to"]] > ORDER[cur]
        if ok:
            state = {"state": h["to"], "since": state["since"], "changed": h["date"], "evidence": h, "_doc": state.get("_doc")}
    return state

def check(state=None, max_docs=6):
    state = state or json.loads((D / "state.json").read_text())
    floor = state.get("changed", state["since"]) if state["state"] in ("terminated", "letter") else state["since"]
    hits = []
    for co, cik in CIKS.items():
        r = json.loads(_get(f"https://data.sec.gov/submissions/CIK{cik}.json"))["filings"]["recent"]
        n = 0
        for i in range(len(r["form"])):
            if r["filingDate"][i] < floor or n >= max_docs: break
            if state["state"] in ("terminated", "letter") and r["filingDate"][i] <= floor: break
            f, items = r["form"][i], set(filter(None, r["items"][i].split(",")))
            if f not in FORMS or (f.startswith("8-K") and items and items <= SKIP_ONLY_ITEMS): continue
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{r['accessionNumber'][i].replace('-', '')}/{r['primaryDocument'][i]}"
            n += 1
            new, ev = classify(co, f, _text(url))
            if new: hits.append({"co": co, "form": f, "date": r["filingDate"][i], "url": url, "to": new, "evidence": ev})
    return apply_hits(state, hits), hits

if __name__ == "__main__":
    import sys
    st = {"state": "pre", "since": sys.argv[1] if len(sys.argv) > 1 else "2026-09-01"}
    print(json.dumps(check(st), indent=1))
