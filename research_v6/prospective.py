"""Research-only fixed model 0.8 validation. Never places or recommends wagers."""
import argparse
import csv
import hashlib
import json
import math
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from predict import predict, load_pair

LEAGUES = set("E0 E1 SP1 D1 I1 F1 N1 P1 B1 T1 SC0".split())
CUTOFF = datetime(2026, 12, 26, tzinfo=timezone.utc)
ARCHIVE_SHA256 = "23e5b26d610a684ae8f5f141343a32762db65f2a76f07a2211173f97dc3b47ff"
WEIGHT = 0.8781355611303937
EVENTS_FIELDS = ("event_id","league","home","away","kickoff_utc","snapshot_utc","market_source","odds_H","odds_D","odds_A")
RESULT_FIELDS = ("event_id","home_goals","away_goals","result_source","confirmed_utc")
def stamp(x):
    t=datetime.fromisoformat(x.replace("Z","+00:00"))
    if t.tzinfo is None: raise ValueError("timezone required")
    return t.astimezone(timezone.utc)
def iso(t): return t.astimezone(timezone.utc).isoformat()
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def digest(r):
    return hashlib.sha256(json.dumps(r,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def read_csv(path,fields):
    with open(path,encoding="utf-8-sig",newline="") as f:
        rd=csv.DictReader(f)
        if not rd.fieldnames or not set(fields).issubset(rd.fieldnames):
            raise ValueError("missing columns: "+", ".join(fields))
        return list(rd)
def load_ledger(path):
    out=[]
    if not Path(path).exists():return out
    previous="0"*64
    for line in Path(path).read_text().splitlines():
        obj=json.loads(line); fingerprint=obj.pop("record_sha256")
        if obj["previous_sha256"]!=previous or digest(obj)!=fingerprint:
            raise ValueError("ledger chain mismatch")
        if obj["model_archive_sha256"]!=ARCHIVE_SHA256:
            raise ValueError("archive identity mismatch")
        if not CUTOFF<=stamp(obj["snapshot_utc"])<=stamp(obj["recorded_utc"])<stamp(obj["kickoff_utc"]):
            raise ValueError("non-prospective ledger record")
        for p in (obj["ensemble08"],obj["market"]):
            if len(p)!=3 or any(not math.isfinite(x) or x<0 for x in p) or not math.isclose(sum(p),1,abs_tol=1e-10):
                raise ValueError("invalid ledger probabilities")
        previous=fingerprint;obj["record_sha256"]=fingerprint;out.append(obj)
    if len({r["event_id"] for r in out})!=len(out):raise ValueError("duplicate event ID")
    return out
def verify_models(model_root,archive):
    if sha(archive)!=ARCHIVE_SHA256: raise ValueError("not the independently verified model ZIP")
    # Verify code and model bytes against the exact, digest-verified ZIP.
    import zipfile
    with zipfile.ZipFile(archive) as z:
        for name in ["predict.py"]+[f"models/{l}_{c}.joblib" for l in sorted(LEAGUES) for c in ("dynamic","boosting")]:
            p=Path(model_root)/name
            if hashlib.sha256(z.read("FonBet_0.8/"+name)).hexdigest()!=sha(p):raise ValueError("model/code mismatch: "+name)
    if Path(__import__("predict").__file__).resolve()!= (Path(model_root)/"predict.py").resolve():
        # A copied script could import another predict.py. Require identical trusted bytes.
        if sha(__import__("predict").__file__)!=sha(Path(model_root)/"predict.py"):raise ValueError("predict.py mismatch")
def capture(events,ledger,model_root,archive):
    verify_models(model_root,archive)
    import fcntl
    Path(ledger).parent.mkdir(parents=True,exist_ok=True)
    exclusions=Counter(); appended=0
    source_sha=sha(events)
    with open(ledger,"a+",encoding="utf-8") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        existing=load_ledger(ledger); seen={r["event_id"] for r in existing}
        previous=existing[-1]["record_sha256"] if existing else "0"*64
        for row in read_csv(events,EVENTS_FIELDS):
            try:
                now=datetime.now(timezone.utc); kickoff=stamp(row["kickoff_utc"]); snap=stamp(row["snapshot_utc"])
                if not CUTOFF<=snap<=now<kickoff:raise ValueError("not prospective")
                if (now-snap).total_seconds()>900:raise ValueError("market snapshot older than 15 minutes")
                if row["event_id"] in seen:raise ValueError("duplicate event_id")
                if row["league"] not in LEAGUES:raise ValueError("league excluded")
                if not all(row[k].strip() for k in ("event_id","home","away","market_source")):raise ValueError("blank identity/source")
                if row["home"]==row["away"]:raise ValueError("identical teams")
                odds=np.array([float(row[k]) for k in ("odds_H","odds_D","odds_A")])
                if not np.isfinite(odds).all() or (odds<=1).any():raise ValueError("invalid 1X2 odds")
                try: probs=predict(Path(model_root)/"models",row["league"],row["home"],row["away"])
                except ValueError as exc:
                    if "Unseen team" in str(exc):raise ValueError("unseen team / name must be verified")
                    raise
                now=datetime.now(timezone.utc)
                if now>=kickoff:raise ValueError("kickoff passed during inference")
                market=(1/odds)/(1/odds).sum()
                for prob in probs.values():
                    if len(prob)!=3 or not np.isfinite(prob).all() or min(prob)<0 or not math.isclose(sum(prob),1,abs_tol=1e-10):raise ValueError("invalid probabilities")
                obj=dict(event_id=row["event_id"],league=row["league"],home=row["home"],away=row["away"],
                    kickoff_utc=iso(kickoff),snapshot_utc=iso(snap),recorded_utc=iso(now),market_source=row["market_source"],
                    odds=odds.tolist(),market=market.tolist(),**probs,model_archive_sha256=ARCHIVE_SHA256,
                    market_input_sha256=source_sha,previous_sha256=previous)
                obj["record_sha256"]=digest(obj)
                f.write(json.dumps(obj,ensure_ascii=False,allow_nan=False)+"\n");f.flush();os.fsync(f.fileno())
                previous=obj["record_sha256"];seen.add(row["event_id"]); appended+=1
            except ValueError as e:exclusions[str(e)]+=1
    return {"recorded":appended,"excluded":dict(exclusions),"ledger_records":len(load_ledger(ledger))}
def scores(p,y):
    p=np.asarray(p);y=np.asarray(y,dtype=int)
    return dict(n=len(y),accuracy=float((p.argmax(1)==y).mean()),
        log_loss=float(-np.log(np.clip(p[np.arange(len(y)),y],1e-15,1)).mean()),
        brier=float(((p-np.eye(3)[y])**2).sum(1).mean()))
def evaluate(ledger,results):
    entries=load_ledger(ledger); by_id={r["event_id"]:r for r in entries}; used={}; ignored=Counter()
    for r in read_csv(results,RESULT_FIELDS):
        event_id=r["event_id"]
        if event_id not in by_id:ignored["no prospective forecast"]+=1;continue
        if event_id in used:raise ValueError("duplicate result "+event_id)
        if not r["result_source"].strip():raise ValueError("result source required")
        t=stamp(r["confirmed_utc"])
        if not stamp(by_id[event_id]["kickoff_utc"])<t<=datetime.now(timezone.utc):raise ValueError("invalid confirmation time")
        h,a=int(r["home_goals"]),int(r["away_goals"])
        if min(h,a)<0:raise ValueError("negative score")
        used[event_id]=0 if h>a else 1 if h==a else 2
    rows=[]
    for league in ["ALL"]+sorted(LEAGUES):
        m=[r for r in entries if r["event_id"] in used and (league=="ALL" or r["league"]==league)]
        if not m:continue
        y=[used[r["event_id"]] for r in m]
        rows.append({"league":league,"ensemble08":scores([r["ensemble08"] for r in m],y),"market":scores([r["market"] for r in m],y)})
    return {"forecasts":len(entries),"matched":len(used),"pending":len(entries)-len(used),"results_input_sha256":sha(results),
        "ignored":dict(ignored),"metrics":rows,"note":"Descriptive research metrics only. Zero rows is no evidence; small samples are inconclusive."}
if __name__=="__main__":
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest="cmd",required=True)
    c=sub.add_parser("capture");c.add_argument("--events",required=True);c.add_argument("--ledger",required=True);c.add_argument("--model-root",required=True);c.add_argument("--archive",required=True)
    e=sub.add_parser("evaluate");e.add_argument("--ledger",required=True);e.add_argument("--results",required=True)
    a=p.parse_args()
    print(json.dumps(capture(a.events,a.ledger,a.model_root,a.archive) if a.cmd=="capture" else evaluate(a.ledger,a.results),indent=2,ensure_ascii=False))
