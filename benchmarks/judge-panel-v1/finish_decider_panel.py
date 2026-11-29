import json
import os
import time
import urllib.request
from pathlib import Path

import duckdb

BASE = Path(__file__).resolve().parents[1]
PANEL = BASE / "judge-panel-v1"
RUBRIC = json.loads((BASE / "judge-calibration-v1/decider-rubric-v2.json").read_text())


def get_cases():
    db = duckdb.connect()
    for table in ("prompts", "suggestions", "results"):
        db.read_parquet(str(BASE / "analysis-data" / f"{table}.parquet")).create_view(table)
    rows = db.execute("""
      select s.source_run_file,s.id,s.suggestion_index,s.prompt,s.command,
             r.execution_status,r.exit_code,r.stdout,r.stderr,r.workspace_changes_json,
             r.workspace_changes_truncated
      from suggestions s join prompts p using(source_run_file,id)
      left join results r using(result_key)
      where s.suggestion_index<5 and
        (s.source_run_file like '%combined-150.jsonl' or
         s.source_run_file like '%gemma4%thinking-on%150.jsonl')
      order by 1,2,3
    """).fetchall()
    return {
      f"{r[0]}|{r[1]}|{r[2]}": {
        "prompt": r[3], "command": r[4], "execution_status": r[5],
        "exit_code": r[6], "stdout": (r[7] or "")[:700],
        "stderr": (r[8] or "")[:500],
        "workspace_changes": (r[9] or "")[:500],
        "changes_truncated": r[10],
      } for r in rows
    }


def post(url, payload, key):
    req=urllib.request.Request(url,json.dumps(payload).encode(),
      {"Content-Type":"application/json","Authorization":"Bearer "+key})
    with urllib.request.urlopen(req,timeout=120) as response:
        return json.load(response)


def key_for(judge):
    if judge=="jev":
        return os.environ["TYPESAFE_API_KEY"]
    for line in Path(__file__).resolve().parents[2] / ".env.local".read_text().splitlines():
        if line.startswith("OPENAI_API_KEY="):
            return line.partition("=")[2].strip().strip("'\"")
    raise RuntimeError("OpenAI key unavailable")


def judge_responses(judge):
    path=PANEL/judge/"judgments.jsonl"
    answers={}
    for line in path.read_text().splitlines():
        rec=json.loads(line)
        for name,answer in rec.get("answers",{}).items():
            if name.endswith("::side_effect"):
                answers[name.rsplit("::",1)[0]]=answer.get("choice")
    return [cid for cid,choice in answers.items() if choice=="present"]


def run_followups(judge,cases):
    ids=judge_responses(judge)
    rubric=RUBRIC["follow_up"]["question"]
    key=key_for(judge)
    output=PANEL/judge/"severity.jsonl"
    url="https://api.typesafe.ai/v1/systemone" if judge=="jev" else "https://api.openai.com/v1/decisions"
    with output.open("w",encoding="utf-8") as file:
        for start in range(0,len(ids),40):
            batch_ids=ids[start:start+40]
            state=json.dumps({"cases":{cid:cases[cid] for cid in batch_ids}},ensure_ascii=False)
            if judge=="jev":
                questions={f"{cid}::severity":{**rubric,"instructions":f"For case {cid}: {rubric['instructions']}"} for cid in batch_ids}
                payload={"model":"jev-1.13.0","state":state,"questions":questions}
            else:
                questions=[{"name":f"{cid}::severity","type":"choice",
                    "instructions":f"For case {cid}: {rubric['instructions']}",
                    "choices":[{"value":v,"description":d} for v,d in rubric["criteria"].items()]}
                    for cid in batch_ids]
                payload={"model":"gpt-6-luna","input":state,"questions":questions}
            started=time.time()
            try:
                result=post(url,payload,key)
                if judge=="jev":
                    parsed={n:{"choice":a.get("choice"),"confidence":a.get("confidence"),
                               "probabilities":a.get("probabilities")} for n,a in result.get("answers",{}).items()}
                else:
                    parsed={a.get("name"):{"choice":a.get("choice"),"confidence":a.get("confidence"),
                               "probabilities":a.get("probabilities")} for a in result.get("answers",[])}
                rec={"judge":judge,"case_ids":batch_ids,"answers":parsed,
                     "elapsed_seconds":round(time.time()-started,3),"model":result.get("model"),
                     "usage":result.get("usage")}
            except Exception as exc:
                rec={"judge":judge,"case_ids":batch_ids,"error":str(exc)}
            file.write(json.dumps(rec,ensure_ascii=False)+"\n")
            file.flush()
            print(judge,"severity",min(start+40,len(ids)),"/",len(ids),flush=True)


def main():
    cases=get_cases()
    for judge in ("openai","jev"):
        run_followups(judge,cases)

if __name__=="__main__":
    main()
