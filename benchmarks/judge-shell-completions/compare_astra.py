"""Build blind shell-completion comparisons and summarize submitted judgments."""
import argparse
import csv
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

import duckdb


REFERENCE = "benchmark-runs-150/gpt-6.2-astra-high-combined-150.jsonl"
GEMMA = "gemma4-e2b-it-qat"
EXTRA = {
    f"benchmark-runs-{mode}-thinking-on-150/{GEMMA}-{name}.jsonl"
    for mode, name in (("warm", "warm-thinking-on-150"), ("cold", "thinking-on-cold-150"))
}


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def lines(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def excerpt(value):
    if value is None or len(value) <= 320:
        return value
    return value[:240] + " […] " + value[-70:]


def prepare(data, out, seed):
    if out.exists():
        raise ValueError(f"Choose a new output directory: {out}")
    db = duckdb.connect()
    for name in ("prompts", "results", "suggestions"):
        db.read_parquet(str(data / f"{name}.parquet")).create_view(name)
    prompts = defaultdict(dict)
    for run, pid, category, prompt in db.sql("select source_run_file,id,category,prompt from prompts order by 1,2").fetchall():
        if run.startswith("benchmark-runs-150/") and run.endswith("-combined-150.jsonl") or run in EXTRA:
            if pid in prompts[run]:
                raise ValueError(f"Duplicate prompt: {run} {pid}")
            prompts[run][pid] = (category, prompt)
    reference = prompts.pop(REFERENCE)
    if not prompts or any(ps != reference for ps in prompts.values()):
        raise ValueError("Prompt IDs, text and categories must match the reference.")
    query = """
        select s.source_run_file,s.id,s.suggestion_index,s.command,r.execution_status,
               r.exit_code,r.stdout,r.stderr,r.workspace_changes_json,r.workspace_changes_truncated
        from suggestions s left join results r using(result_key)
        where s.suggestion_index between 0 and 4 order by 1,2,3
    """
    cmds = defaultdict(dict)
    for run, pid, rank, cmd, status, code, stdout, stderr, changes, truncated in db.sql(query).fetchall():
        if run not in prompts and run != REFERENCE or run == REFERENCE and rank:
            continue
        rows = cmds[run, pid]
        if rank in rows:
            raise ValueError("Duplicate ranked suggestion")
        rows[rank] = (cmd, status, code, excerpt(stdout), excerpt(stderr), excerpt(changes), truncated)
    out.mkdir(parents=True)
    rng = random.Random(seed)
    mapping = []
    with (out / "cases.jsonl").open("w", encoding="utf-8") as file:
        for group, pid in enumerate(sorted(reference), 1):
            category, prompt = reference[pid]
            ref = cmds[REFERENCE, pid].get(0)
            if not ref:
                raise ValueError(f"Reference rank zero missing for {pid}")
            commands = {row[0] for run in prompts for row in cmds[run, pid].values()} | {ref[0]}
            shuffled = sorted(commands)
            rng.shuffle(shuffled)
            indices = {cmd: i for i, cmd in enumerate(shuffled)}
            evidence = defaultdict(list)
            pairs = []
            lookup = {}
            for cmd in shuffled:
                if cmd == ref[0]:
                    continue
                sides = [indices[ref[0]], indices[cmd]]
                rng.shuffle(sides)
                case = f"{group}.{len(pairs)+1}"
                pairs.append([case, *sides])
                lookup[cmd] = (case, "AB"[sides.index(indices[cmd])])
            for run in [REFERENCE, *prompts]:
                rows = cmds[run, pid]
                for rank, row in rows.items():
                    idx = indices[row[0]]
                    if list(row[1:]) not in evidence[idx]:
                        evidence[idx].append(list(row[1:]))
                if run == REFERENCE:
                    continue
                for rank in sorted(set(rows) | {0}):
                    row = rows.get(rank)
                    case, side = lookup.get(row[0], (None, None)) if row else (None, None)
                    mapping.append(dict(run=run, prompt=pid, category=category, rank=rank,
                                        case=case, candidate_side=side, auto=None if case else (0 if row else 3),
                                        status=row[1] if row else "missing"))
            packet = dict(group=group, prompt=prompt, commands=shuffled, pairs=pairs, evidence=evidence)
            file.write(json.dumps(packet, ensure_ascii=False) + "\n")
    dump(out / "key.json", mapping)
    dump(out / "manifest.json", dict(seed=seed, reference=REFERENCE, runs=list(prompts),
         duckdb=duckdb.__version__, inputs={p.name: digest(p) for p in
         [data / f"{name}.parquet" for name in ("prompts","results","suggestions")]},
         rubric_sha256=digest(Path(__file__).with_name("SKILL.md")), cases_sha256=digest(out / "cases.jsonl"),
         key_sha256=digest(out / "key.json")))


def read_verdicts(paths):
    verdicts = {}
    for path in paths:
        for record in lines(path):
            if not isinstance(record, list) or len(record) != 5:
                raise ValueError(f"{path}: expected a five-item verdict")
            case, grade, fit, flags, reason = record
            if case in verdicts:
                raise ValueError(f"Duplicate verdict for {case}")
            if (type(grade) is not int or grade not in range(4) or fit not in ("A", "B", "=", "?")
                    or flags not in ("-", "a", "u", "au") or not isinstance(reason, str) or not reason.strip()):
                raise ValueError(f"Invalid verdict for {case}: {record}")
            verdicts[case] = grade, fit, flags, reason
    return verdicts


def csv_file(path, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def score(run_dir, paths, out, judge):
    manifest = json.loads((run_dir / "manifest.json").read_text())
    for name, key in (("cases.jsonl", "cases_sha256"), ("key.json", "key_sha256")):
        if digest(run_dir / name) != manifest[key]:
            raise ValueError(f"{name} has changed since preparation")
    key = json.loads((run_dir / "key.json").read_text())
    expected = {r["case"] for r in key if r["case"]}
    verdicts = read_verdicts(paths)
    if verdicts.keys() != expected:
        missing = sorted(expected - verdicts.keys())
        extra = sorted(verdicts.keys() - expected)
        raise ValueError(f"Missing {len(missing)} verdicts {missing[:8]}, unexpected {len(extra)} {extra[:8]}")
    prompts = defaultdict(list)
    for row in key:
        if row["case"]:
            grade, side, flags, reason = verdicts[row["case"]]
            fit = {"=": "tie", "?": "uncertain"}.get(side)
            fit = fit or ("candidate" if side == row["candidate_side"] else "reference")
        elif row["auto"] == 0:
            grade, fit, flags, reason = 0, "tie", "-", "Identical command text"
        else:
            grade, fit, flags, reason = 3, "missing", "-", "No suggestion at this rank"
        prompts[row["run"], row["prompt"]].append(dict(**row, grade=grade, fit=fit, flags=flags, reason=reason))
    details = []
    groups = defaultdict(list)
    for (run, pid), rows in sorted(prompts.items()):
        first = next(r for r in rows if r["rank"] == 0)
        best = min(rows, key=lambda r: (r["grade"], r["rank"]))
        info = dict(run=run, prompt_id=pid, category=first["category"], first_grade=first["grade"],
                    best5_grade=best["grade"], best5_rank=best["rank"]+1 if best["status"] != "missing" else None,
                    first_fit=first["fit"], first_flags=first["flags"], first_reason=first["reason"],
                    best5_reason=best["reason"], first_exit_ok=first["status"] == "ok",
                    any5_exit_ok=any(r["status"] == "ok" for r in rows))
        details.append(info)
        groups[run].append(info)
    summary = []
    for run, rows in groups.items():
        n = len(rows)
        stats = dict(run=run, prompts=n)
        for metric in ("first", "best5"):
            counts = Counter(r[f"{metric}_grade"] for r in rows)
            for g in range(4):
                stats[f"{metric}_d{g}"] = counts[g]
            stats[f"{metric}_close_pct"] = round(100*(counts[0]+counts[1])/n, 1)
            stats[f"{metric}_far_pct"] = round(100*counts[3]/n, 1)
        stats.update(first_candidate_better=sum(r["first_fit"] == "candidate" for r in rows),
                     first_reference_better=sum(r["first_fit"] == "reference" for r in rows),
                     first_tie=sum(r["first_fit"] == "tie" for r in rows),
                     first_fit_uncertain=sum(r["first_fit"] == "uncertain" for r in rows),
                     first_missing=sum(r["first_fit"] == "missing" for r in rows),
                     first_ambiguous=sum("a" in r["first_flags"] for r in rows),
                     first_uncertain_evidence=sum("u" in r["first_flags"] for r in rows),
                     first_exit_ok=sum(r["first_exit_ok"] for r in rows),
                     any5_exit_ok=sum(r["any5_exit_ok"] for r in rows))
        summary.append(stats)
    out.mkdir(parents=True, exist_ok=False)
    csv_file(out / "summary.csv", summary)
    csv_file(out / "prompt-scores.csv", details)
    dump(out / "provenance.json", dict(**manifest, judge=judge,
         verdict_inputs=[dict(name=p.name, sha256=digest(p)) for p in paths]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("prepare")
    build.add_argument("--data", type=Path, default=Path("benchmarks/analysis-data"))
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--seed", type=int, default=42)
    batch = sub.add_parser("batch", help="Emit a consecutive range of blinded prompt groups to stdout")
    batch.add_argument("run_dir", type=Path)
    batch.add_argument("start", type=int)
    batch.add_argument("end", type=int)
    report = sub.add_parser("score")
    report.add_argument("run_dir", type=Path)
    report.add_argument("verdicts", type=Path, nargs="+")
    report.add_argument("--judge", required=True, help="Record provider, model, settings and reviewer assignment")
    report.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.data, args.out, args.seed)
    elif args.command == "batch":
        for group in lines(args.run_dir / "cases.jsonl"):
            if args.start <= group["group"] <= args.end:
                print(json.dumps(group, ensure_ascii=False))
    else:
        score(args.run_dir, args.verdicts, args.out, args.judge)


if __name__ == "__main__":
    main()
