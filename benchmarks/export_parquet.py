#!/usr/bin/env python3
"""Build a queryable Parquet copy of benchmark runs and command results."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Iterable, Sequence

import duckdb


CONVERTER_VERSION = "1.0.0"
INSERT_BATCH_SIZE = 1000

PROMPT_COLUMNS = [
    ("source_run_file", "VARCHAR"),
    ("source_run_sha256", "VARCHAR"),
    ("source_line_number", "BIGINT"),
    ("id", "VARCHAR"),
    ("category", "VARCHAR"),
    ("prompt", "VARCHAR"),
    ("status", "VARCHAR"),
    ("duration_ms", "DOUBLE"),
    ("error", "VARCHAR"),
    ("suggestion_count", "BIGINT"),
    ("actual_suggestion_count", "BIGINT"),
    ("source_run", "VARCHAR"),
    ("source_runs_json", "VARCHAR"),
]

SUGGESTION_COLUMNS = [
    ("result_key", "VARCHAR"),
    ("source_run_file", "VARCHAR"),
    ("source_run_sha256", "VARCHAR"),
    ("source_line_number", "BIGINT"),
    ("id", "VARCHAR"),
    ("category", "VARCHAR"),
    ("prompt", "VARCHAR"),
    ("suggestion_index", "BIGINT"),
    ("command", "VARCHAR"),
    ("command_sha256", "VARCHAR"),
]

RUN_FILE_COLUMNS = [
    ("source_run_file", "VARCHAR"),
    ("source_run_sha256", "VARCHAR"),
    ("source_summary_file", "VARCHAR"),
    ("source_summary_sha256", "VARCHAR"),
    ("summary_json", "VARCHAR"),
    ("prompt_count", "BIGINT"),
    ("suggestion_count", "BIGINT"),
    ("source_records_without_suggestions", "BIGINT"),
]

RESULT_COLUMNS = [
    ("schema_version", "INTEGER"),
    ("execution_batch_id", "VARCHAR"),
    ("result_key", "VARCHAR"),
    ("source_run_file", "VARCHAR"),
    ("id", "VARCHAR"),
    ("category", "VARCHAR"),
    ("prompt", "VARCHAR"),
    ("suggestion_index", "BIGINT"),
    ("source_line_number", "BIGINT"),
    ("command", "VARCHAR"),
    ("command_sha256", "VARCHAR"),
    ("environment_sha256", "VARCHAR"),
    ("worker_id", "VARCHAR"),
    ("worker_attempt_number", "BIGINT"),
    ("worker_lease_id", "VARCHAR"),
    ("controller_received_at_utc", "VARCHAR"),
    ("execution_status", "VARCHAR"),
    ("exit_code", "INTEGER"),
    ("timed_out", "BOOLEAN"),
    ("started_at_utc", "VARCHAR"),
    ("finished_at_utc", "VARCHAR"),
    ("duration_ms", "DOUBLE"),
    ("timeout_seconds", "DOUBLE"),
    ("stdout", "VARCHAR"),
    ("stderr", "VARCHAR"),
    ("workspace_changes_json", "VARCHAR"),
    ("workspace_changes_truncated", "BOOLEAN"),
    ("fixture_json", "VARCHAR"),
    ("process_usage_json", "VARCHAR"),
    ("extra_fields_json", "VARCHAR"),
]

ATTEMPT_COLUMNS = [
    ("result_key", "VARCHAR"),
    ("event", "VARCHAR"),
    ("lease_id", "VARCHAR"),
    ("worker_id", "VARCHAR"),
    ("attempt_number", "BIGINT"),
    ("lease_seconds", "DOUBLE"),
    ("recorded_at_utc", "VARCHAR"),
    ("extra_fields_json", "VARCHAR"),
]

BATCH_METADATA_COLUMNS = [
    ("execution_batch_id", "VARCHAR"),
    ("schema_version", "INTEGER"),
    ("run_status", "VARCHAR"),
    ("started_at_utc", "VARCHAR"),
    ("updated_at_utc", "VARCHAR"),
    ("finished_at_utc", "VARCHAR"),
    ("expected_suggestions", "BIGINT"),
    ("attempted_suggestions", "BIGINT"),
    ("remaining_suggestions", "BIGINT"),
    ("registered_workers_json", "VARCHAR"),
    ("execution_status_counts_json", "VARCHAR"),
    ("source_runs_json", "VARCHAR"),
    ("storage_policy_json", "VARCHAR"),
    ("results_file", "VARCHAR"),
    ("results_sha256", "VARCHAR"),
    ("attempts_file", "VARCHAR"),
    ("attempts_sha256", "VARCHAR"),
    ("environment_file", "VARCHAR"),
    ("environment_sha256", "VARCHAR"),
    ("summary_file", "VARCHAR"),
    ("summary_sha256", "VARCHAR"),
    ("environment_json", "VARCHAR"),
    ("summary_json", "VARCHAR"),
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def make_result_key(source_run_file: str, record_id: str, suggestion_index: int) -> str:
    payload = json.dumps(
        [source_run_file, record_id, suggestion_index],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def read_json(path: Path) -> object:
    with path.open("r", encoding="utf-8") as source:
        return json.load(source)


def read_jsonl(path: Path) -> Iterable[tuple[int, dict[str, object]]]:
    with path.open("r", encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON in {path} at line {line_number}: {exc}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"Expected a JSON object in {path} at line {line_number}.")
            yield line_number, record


def optional_json(path: Path) -> object | None:
    return read_json(path) if path.is_file() else None


def optional_sha256(path: Path) -> str | None:
    return sha256_file(path) if path.is_file() else None


def json_column(value: object) -> str | None:
    return None if value is None else canonical_json(value)


def relative_path(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def insert_parquet(
    connection: duckdb.DuckDBPyConnection,
    output_dir: Path,
    table_name: str,
    columns: Sequence[tuple[str, str]],
    rows: Iterable[tuple[object, ...]],
) -> int:
    definition = ", ".join(f"{name} {kind}" for name, kind in columns)
    column_names = ", ".join(name for name, _ in columns)
    placeholders = ", ".join("?" for _ in columns)
    connection.execute(f"CREATE TABLE {table_name} ({definition})")
    insert_sql = f"INSERT INTO {table_name} ({column_names}) VALUES ({placeholders})"
    batch: list[tuple[object, ...]] = []
    row_count = 0
    for row in rows:
        batch.append(row)
        if len(batch) >= INSERT_BATCH_SIZE:
            connection.executemany(insert_sql, batch)
            row_count += len(batch)
            batch.clear()
    if batch:
        connection.executemany(insert_sql, batch)
        row_count += len(batch)

    parquet_path = (output_dir / f"{table_name}.parquet").resolve().as_posix()
    escaped_path = parquet_path.replace("'", "''")
    connection.execute(
        f"COPY {table_name} TO '{escaped_path}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    return row_count


def load_run_data(runs_root: Path) -> tuple[list[tuple[object, ...]], ...]:
    run_files = sorted(path for path in runs_root.rglob("*.jsonl") if path.is_file())
    if not run_files:
        raise ValueError(f"No .jsonl run files found under {runs_root}.")

    prompts: list[tuple[object, ...]] = []
    suggestions: list[tuple[object, ...]] = []
    run_file_rows: list[tuple[object, ...]] = []
    source_suggestions: dict[tuple[str, str, int], tuple[str, str]] = {}
    source_prompt_keys: set[tuple[str, str]] = set()

    for run_path in run_files:
        source_run_file = run_path.relative_to(runs_root).as_posix()
        source_run_sha256 = sha256_file(run_path)
        summary_path = Path(f"{run_path}.summary.json")
        summary = optional_json(summary_path)
        if summary is not None and not isinstance(summary, dict):
            raise ValueError(f"Run summary must be a JSON object: {summary_path}")

        run_prompt_count = 0
        run_suggestion_count = 0
        no_suggestion_count = 0
        for line_number, record in read_jsonl(run_path):
            record_id = record.get("id")
            if not isinstance(record_id, str):
                raise ValueError(f"Missing string id in {run_path} at line {line_number}.")
            prompt_key = (source_run_file, record_id)
            if prompt_key in source_prompt_keys:
                raise ValueError(f"Duplicate source prompt key {prompt_key!r}.")
            source_prompt_keys.add(prompt_key)

            commands = record.get("suggestions", [])
            if commands is None:
                commands = []
            if not isinstance(commands, list) or any(not isinstance(item, str) for item in commands):
                raise ValueError(
                    f"Expected a string array in suggestions in {run_path} at line {line_number}."
                )

            prompts.append(
                (
                    source_run_file,
                    source_run_sha256,
                    line_number,
                    record_id,
                    record.get("category"),
                    record.get("prompt"),
                    record.get("status"),
                    record.get("duration_ms"),
                    record.get("error"),
                    record.get("suggestion_count"),
                    len(commands),
                    record.get("source_run"),
                    json_column(record.get("source_runs")),
                )
            )
            run_prompt_count += 1
            if not commands:
                no_suggestion_count += 1

            for suggestion_index, command in enumerate(commands):
                command_sha256 = sha256_text(command)
                result_key = make_result_key(source_run_file, record_id, suggestion_index)
                identity = (source_run_file, record_id, suggestion_index)
                if identity in source_suggestions:
                    raise ValueError(f"Duplicate source suggestion key {identity!r}.")
                source_suggestions[identity] = (result_key, command_sha256)
                suggestions.append(
                    (
                        result_key,
                        source_run_file,
                        source_run_sha256,
                        line_number,
                        record_id,
                        record.get("category"),
                        record.get("prompt"),
                        suggestion_index,
                        command,
                        command_sha256,
                    )
                )
                run_suggestion_count += 1

        run_file_rows.append(
            (
                source_run_file,
                source_run_sha256,
                relative_path(summary_path, runs_root) if summary_path.is_file() else None,
                optional_sha256(summary_path),
                json_column(summary),
                run_prompt_count,
                run_suggestion_count,
                no_suggestion_count,
            )
        )

    return prompts, suggestions, run_file_rows, source_suggestions


def result_rows(
    results_path: Path,
    source_suggestions: dict[tuple[str, str, int], tuple[str, str]],
) -> tuple[Iterable[tuple[object, ...]], Counter[str], int]:
    status_counts: Counter[str] = Counter()
    seen_keys: set[str] = set()
    unknown_fields = {
        "schema_version", "execution_batch_id", "result_key", "source_run_file", "id",
        "category", "prompt", "suggestion_index", "source_line_number", "command",
        "command_sha256", "environment_sha256", "worker_id", "worker_attempt_number",
        "worker_lease_id", "controller_received_at_utc", "execution_status", "exit_code",
        "timed_out", "started_at_utc", "finished_at_utc", "duration_ms", "timeout_seconds",
        "stdout", "stderr", "workspace_changes", "workspace_changes_truncated", "fixture",
        "process_usage",
    }

    rows: list[tuple[object, ...]] = []
    for line_number, record in read_jsonl(results_path):
        source_run_file = record.get("source_run_file")
        record_id = record.get("id")
        suggestion_index = record.get("suggestion_index")
        if (
            not isinstance(source_run_file, str)
            or not isinstance(record_id, str)
            or not isinstance(suggestion_index, int)
            or isinstance(suggestion_index, bool)
        ):
            raise ValueError(f"Missing source suggestion identity in {results_path} at line {line_number}.")

        identity = (source_run_file, record_id, suggestion_index)
        source = source_suggestions.get(identity)
        if source is None:
            raise ValueError(f"Result at line {line_number} has no matching source suggestion: {identity!r}.")
        expected_result_key, expected_command_sha256 = source
        if record.get("result_key") != expected_result_key:
            raise ValueError(f"Invalid result_key in {results_path} at line {line_number}.")
        if record.get("command_sha256") != expected_command_sha256:
            raise ValueError(f"Command hash does not match the source suggestion at line {line_number}.")
        if record.get("result_key") in seen_keys:
            raise ValueError(f"Duplicate result_key in {results_path} at line {line_number}.")
        seen_keys.add(str(record["result_key"]))

        status = record.get("execution_status")
        if isinstance(status, str):
            status_counts[status] += 1
        rows.append(
            (
                record.get("schema_version"),
                record.get("execution_batch_id"),
                record.get("result_key"),
                source_run_file,
                record_id,
                record.get("category"),
                record.get("prompt"),
                suggestion_index,
                record.get("source_line_number"),
                record.get("command"),
                record.get("command_sha256"),
                record.get("environment_sha256"),
                record.get("worker_id"),
                record.get("worker_attempt_number"),
                record.get("worker_lease_id"),
                record.get("controller_received_at_utc"),
                status,
                record.get("exit_code"),
                record.get("timed_out"),
                record.get("started_at_utc"),
                record.get("finished_at_utc"),
                record.get("duration_ms"),
                record.get("timeout_seconds"),
                record.get("stdout"),
                record.get("stderr"),
                json_column(record.get("workspace_changes")),
                record.get("workspace_changes_truncated"),
                json_column(record.get("fixture")),
                json_column(record.get("process_usage")),
                json_column({key: value for key, value in record.items() if key not in unknown_fields}),
            )
        )

    return rows, status_counts, len(seen_keys)


def attempt_rows(
    attempts_path: Path | None,
    source_suggestions: dict[tuple[str, str, int], tuple[str, str]],
) -> tuple[list[tuple[object, ...]], int]:
    if attempts_path is None:
        return [], 0
    rows: list[tuple[object, ...]] = []
    known_fields = {
        "result_key", "event", "lease_id", "worker_id", "attempt_number", "lease_seconds",
        "recorded_at_utc",
    }
    source_keys = {result_key for result_key, _ in source_suggestions.values()}
    for line_number, record in read_jsonl(attempts_path):
        result_key = record.get("result_key")
        if not isinstance(result_key, str) or result_key not in source_keys:
            raise ValueError(f"Unknown result_key in {attempts_path} at line {line_number}.")
        rows.append(
            (
                result_key,
                record.get("event"),
                record.get("lease_id"),
                record.get("worker_id"),
                record.get("attempt_number"),
                record.get("lease_seconds"),
                record.get("recorded_at_utc"),
                json_column({key: value for key, value in record.items() if key not in known_fields}),
            )
        )
    return rows, len({row[0] for row in rows})


def batch_metadata_row(
    summary: object | None,
    environment: object | None,
    results_path: Path,
    attempts_path: Path | None,
    summary_path: Path,
    environment_path: Path,
    benchmark_root: Path,
) -> tuple[object, ...]:
    if summary is not None and not isinstance(summary, dict):
        raise ValueError(f"Results summary must be a JSON object: {summary_path}")
    return (
        summary.get("execution_batch_id") if summary else None,
        summary.get("schema_version") if summary else None,
        summary.get("run_status") if summary else None,
        summary.get("started_at_utc") if summary else None,
        summary.get("updated_at_utc") if summary else None,
        summary.get("finished_at_utc") if summary else None,
        summary.get("expected_suggestions") if summary else None,
        summary.get("attempted_suggestions") if summary else None,
        summary.get("remaining_suggestions") if summary else None,
        json_column(summary.get("registered_workers")) if summary else None,
        json_column(summary.get("execution_status_counts")) if summary else None,
        json_column(summary.get("source_runs")) if summary else None,
        json_column(summary.get("storage_policy")) if summary else None,
        relative_path(results_path, benchmark_root),
        sha256_file(results_path),
        relative_path(attempts_path, benchmark_root)
        if attempts_path is not None and attempts_path.is_file()
        else None,
        optional_sha256(attempts_path) if attempts_path is not None else None,
        relative_path(environment_path, benchmark_root) if environment_path.is_file() else None,
        optional_sha256(environment_path),
        relative_path(summary_path, benchmark_root) if summary_path.is_file() else None,
        optional_sha256(summary_path),
        json_column(environment),
        json_column(summary),
    )


def validate_output_location(output_dir: Path, protected_paths: Sequence[Path]) -> None:
    resolved_output = output_dir.resolve()
    for protected in protected_paths:
        resolved_protected = protected.resolve()
        if (
            resolved_output == resolved_protected
            or resolved_output in resolved_protected.parents
            or resolved_protected in resolved_output.parents
        ):
            raise ValueError(
                f"Output directory {resolved_output} overlaps an input path {resolved_protected}."
            )


def publish_staging_directory(staging: Path, output_dir: Path, replace: bool) -> None:
    if not output_dir.exists():
        os.replace(staging, output_dir)
        return
    if not replace:
        raise FileExistsError(
            f"Output directory already exists: {output_dir}. Use --replace to regenerate it."
        )
    if output_dir.is_symlink() or not output_dir.is_dir():
        raise ValueError(f"Refusing to replace non-directory or symlink: {output_dir}")

    backup = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.backup-", dir=output_dir.parent))
    backup.rmdir()
    os.replace(output_dir, backup)
    try:
        os.replace(staging, output_dir)
    except Exception:
        os.replace(backup, output_dir)
        raise
    shutil.rmtree(backup)


def parse_args() -> argparse.Namespace:
    benchmark_root = Path(__file__).resolve().parent
    results_default = benchmark_root / "exported-results" / "remote-results-clean.jsonl"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-root", type=Path, default=benchmark_root / "runs")
    parser.add_argument("--results", type=Path, default=results_default)
    parser.add_argument("--attempts", type=Path, default=Path(f"{results_default}.attempts.jsonl"))
    parser.add_argument("--summary", type=Path, default=Path(f"{results_default}.summary.json"))
    parser.add_argument("--environment", type=Path, default=Path(f"{results_default}.environment.json"))
    parser.add_argument("--output-dir", type=Path, default=benchmark_root / "analysis-data")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing analysis dataset after the new one has been built successfully",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    runs_root = args.runs_root.resolve()
    results_path = args.results.resolve()
    attempts_path = args.attempts.resolve() if args.attempts.is_file() else None
    summary_path = args.summary.resolve()
    environment_path = args.environment.resolve()
    output_dir = args.output_dir.resolve()
    benchmark_root = Path(__file__).resolve().parent

    if not runs_root.is_dir():
        raise ValueError(f"Runs root is not a directory: {runs_root}")
    if not results_path.is_file():
        raise FileNotFoundError(f"Results journal does not exist: {results_path}")
    protected_paths = [runs_root, results_path]
    protected_paths.extend(path for path in (attempts_path, summary_path, environment_path) if path)
    validate_output_location(output_dir, protected_paths)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    if output_dir.exists() and not args.replace:
        raise FileExistsError(
            f"Output directory already exists: {output_dir}. Use --replace to regenerate it."
        )

    prompts, suggestions, run_file_rows, source_suggestions = load_run_data(runs_root)
    result_data, status_counts, result_count = result_rows(results_path, source_suggestions)
    attempts, attempt_result_key_count = attempt_rows(attempts_path, source_suggestions)
    summary = optional_json(summary_path)
    environment = optional_json(environment_path)
    if environment is not None and not isinstance(environment, dict):
        raise ValueError(f"Environment metadata must be a JSON object: {environment_path}")
    metadata = batch_metadata_row(
        summary,
        environment,
        results_path,
        attempts_path,
        summary_path,
        environment_path,
        benchmark_root,
    )

    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.staging-", dir=output_dir.parent))
    try:
        connection = duckdb.connect(database=":memory:")
        try:
            counts = {
                "prompts": insert_parquet(connection, staging, "prompts", PROMPT_COLUMNS, prompts),
                "suggestions": insert_parquet(
                    connection, staging, "suggestions", SUGGESTION_COLUMNS, suggestions
                ),
                "run_files": insert_parquet(
                    connection, staging, "run_files", RUN_FILE_COLUMNS, run_file_rows
                ),
                "results": insert_parquet(connection, staging, "results", RESULT_COLUMNS, result_data),
                "attempt_events": insert_parquet(
                    connection, staging, "attempt_events", ATTEMPT_COLUMNS, attempts
                ),
                "batch_metadata": insert_parquet(
                    connection, staging, "batch_metadata", BATCH_METADATA_COLUMNS, [metadata]
                ),
            }
        finally:
            connection.close()

        result_run_files = sorted({row[3] for row in result_data})
        manifest = {
            "format_version": 1,
            "converter_version": CONVERTER_VERSION,
            "duckdb_version": duckdb.__version__,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "join_key": ["source_run_file", "id", "suggestion_index"],
            "result_key": "SHA-256 of compact JSON [source_run_file, id, suggestion_index]",
            "inputs": {
                "runs_root": str(runs_root),
                "results_file": str(results_path),
                "results_sha256": sha256_file(results_path),
                "attempts_file": str(attempts_path) if attempts_path else None,
                "attempts_sha256": optional_sha256(attempts_path) if attempts_path else None,
                "summary_file": str(summary_path) if summary_path.is_file() else None,
                "summary_sha256": optional_sha256(summary_path),
                "environment_file": str(environment_path) if environment_path.is_file() else None,
                "environment_sha256": optional_sha256(environment_path),
            },
            "counts": {
                **counts,
                "result_statuses": dict(sorted(status_counts.items())),
                "joined_result_rows": result_count,
                "attempt_result_keys": attempt_result_key_count,
                "source_run_files_with_executed_suggestions": len(result_run_files),
            },
            "tables": {
                "prompts": "prompts.parquet",
                "suggestions": "suggestions.parquet",
                "run_files": "run_files.parquet",
                "results": "results.parquet",
                "attempt_events": "attempt_events.parquet",
                "batch_metadata": "batch_metadata.parquet",
            },
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        publish_staging_directory(staging, output_dir, args.replace)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise

    print(f"Parquet analysis dataset written to {output_dir}")
    print(", ".join(f"{name}={count}" for name, count in counts.items()))


if __name__ == "__main__":
    main()
