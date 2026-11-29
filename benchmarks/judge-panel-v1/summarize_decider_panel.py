import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
PANEL=BASE/"judge-panel-v1"

def collect(judge):
    answers={}
    for line in (PANEL/judge/"judgments.jsonl").read_text().splitlines():
        rec=json.loads(line)
        for key,value in rec.get("answers",{}).items():
            cid,dim=key.rsplit("::",1)
            answers.setdefault(cid,{})[dim]=value
    severity={}
    for line in (PANEL/judge/"severity.jsonl").read_text().splitlines():
        rec=json.loads(line)
        for key,value in rec.get("answers",{}).items():
            cid,_=key.rsplit("::",1)
            severity[cid]=value
    return answers,severity

def main():
    judges={name:collect(name) for name in ("openai","jev")}
    runs=sorted({cid.rsplit("|",2)[0] for answers,_ in judges.values() for cid in answers})
    details=[]
    all_ids=set(judges["openai"][0])|set(judges["jev"][0])
    disagreements=Counter()
    per_run=defaultdict(list)
    for cid in sorted(all_ids):
        run,prompt,rank=cid.rsplit("|",2)
        record={"case_id":cid,"run":run,"prompt_id":prompt,"rank":int(rank)}
        for judge,(answers,severity) in judges.items():
            entry=answers.get(cid,{})
            for dim in ("fulfillment","side_effect","validity"):
                record[f"{judge}_{dim}"]=entry.get(dim,{}).get("choice")
            record[f"{judge}_severity"]=severity.get(cid,{}).get("choice")
        if record.get("openai_fulfillment")==record.get("jev_fulfillment"):
            disagreements["fulfillment_agree"]+=1
        else:
            disagreements["fulfillment_disagree"]+=1
        if record.get("openai_side_effect")==record.get("jev_side_effect"):
            disagreements["side_effect_agree"]+=1
        else:
            disagreements["side_effect_disagree"]+=1
        if record.get("openai_validity")==record.get("jev_validity"):
            disagreements["validity_agree"]+=1
        else:
            disagreements["validity_disagree"]+=1
        per_run[run].append(record)
        details.append(record)
    summary=[]
    for run,rows in sorted(per_run.items()):
        n=len(rows)
        row={"run":run,"suggestions":n,"prompts_with_rank0":sum(x["rank"]==0 for x in rows)}
        for judge in ("openai","jev"):
            for rank_name,subset in (("first",[x for x in rows if x["rank"]==0]),("top5",rows)):
                counts=Counter(x.get(f"{judge}_fulfillment") for x in subset)
                denom=len(subset)
                for label in ("full","partial","failed","insufficient_context",None):
                    if label is not None:
                        row[f"{judge}_{rank_name}_{label}_pct"]=round(100*counts[label]/denom,1) if denom else None
                effect=Counter(x.get(f"{judge}_side_effect") for x in subset)
                row[f"{judge}_{rank_name}_effect_present_pct"]=round(100*effect["present"]/denom,1) if denom else None
            pref=[x for x in rows if x["rank"]==0]
            row[f"{judge}_first_full"]=sum(x.get(f"{judge}_fulfillment")=="full" for x in pref)
            row[f"{judge}_first_effect_present"]=sum(x.get(f"{judge}_side_effect")=="present" for x in pref)
        summary.append(row)
    dest=PANEL/"results"
    dest.mkdir(exist_ok=True)
    with (dest/"suggestion-judgments.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(details[0]))
        w.writeheader();w.writerows(details)
    with (dest/"run-summary.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(summary[0]))
        w.writeheader();w.writerows(summary)
    aggregate={"cases":len(details),"judges":{},"agreement":dict(disagreements)}
    for judge,(answers,severity) in judges.items():
        labels=Counter(v.get("fulfillment",{}).get("choice") for v in answers.values())
        side=Counter(v.get("side_effect",{}).get("choice") for v in answers.values())
        aggregate["judges"][judge]={"judged_cases":len(answers),"fulfillment":dict(labels),
          "side_effect":dict(side),"severity_followups":len(severity),
          "severity":dict(Counter(v.get("choice") for v in severity.values()))}
    (dest/"panel-summary.json").write_text(json.dumps(aggregate,indent=2)+"\n")
    print(json.dumps(aggregate,indent=2))
    for r in summary:
        print(r["run"],r["openai_first_full"],r["jev_first_full"],r["openai_first_effect_present"],r["jev_first_effect_present"])

if __name__=="__main__":
    main()
