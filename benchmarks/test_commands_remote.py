#!/usr/bin/env python3
"""Run corpus suggestions with a durable controller and disposable worker.

The controller owns the source runs and append-only result journal. Workers
request one leased suggestion, execute it with the sandbox in test_commands.py,
and upload the result over verified HTTPS. The controller acknowledges a result
only after its JSONL record has been fsynced.

This module uses only the Python standard library plus the dependencies of
test_commands.py. It does not provision cloud VMs or firewall rules.
"""

import argparse
import hmac
import json
import os
import platform
import re
import shutil
import ssl
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import test_commands as runner


MAX_REQUEST_BYTES = 16 * 1024 * 1024
WORKER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
TERMINAL_ATTEMPT_EVENTS = {
    "lease_expired",
    "result_committed",
    "controller_restart",
    "result_already_durable",
}


def canonical_json_bytes(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def read_token(path):
    path = Path(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Token path must be a regular file: {path}")
    if info.st_mode & 0o077:
        raise ValueError(
            f"Token file permissions must exclude group/other access: {path}"
        )
    token = path.read_text(encoding="utf-8").strip()
    if len(token.encode("utf-8")) < 32:
        raise ValueError("The shared API token must contain at least 32 bytes.")
    return token


def ensure_controller_storage(args, runs_root):
    output_parent = args.output.resolve().parent
    if not output_parent.is_dir():
        raise ValueError(f"Output directory does not exist: {output_parent}")
    try:
        args.output.resolve().relative_to(runs_root.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("Output must be outside --runs-root.")
    if output_parent.stat().st_dev == Path("/").stat().st_dev:
        raise ValueError(
            "Controller output must not be on the root filesystem; mount a separate persistent disk."
        )


def event_records(path):
    records = []
    valid_end = 0
    with Path(path).open("rb") as source:
        while True:
            line = source.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                break
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid complete attempt event near byte {valid_end}."
                ) from exc
            if not isinstance(value, dict):
                raise TypeError(f"Invalid attempt event near byte {valid_end}.")
            records.append(value)
            valid_end += len(line)
    if Path(path).stat().st_size != valid_end:
        with Path(path).open("r+b") as output:
            output.truncate(valid_end)
            output.flush()
            os.fsync(output.fileno())
    return records


class EventJournal:
    """Append-only, fsynced attempt events; duplicate event keys are expected."""

    def __init__(self, path, resume=False):
        self.path = Path(path)
        if resume:
            if not self.path.is_file():
                raise ValueError("--resume requires an existing attempt journal.")
            self.events = event_records(self.path)
            self.descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND)
        else:
            self.events = []
            self.descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600
            )
            runner.fsync_directory(self.path.parent)

    def append(self, value):
        if self.descriptor is None:
            raise RuntimeError("Attempt journal is closed.")
        encoded = (
            json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        runner.write_all(self.descriptor, encoded)
        os.fsync(self.descriptor)
        self.events.append(value)

    def close(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def load_candidates(runs):
    candidates = {}
    for candidate in runner.iter_candidates(runs):
        key = runner.result_key(
            candidate["source_run_file"], candidate["id"], candidate["suggestion_index"]
        )
        if key in candidates:
            raise ValueError(f"Duplicate source result key: {key}")
        candidates[key] = candidate
    return candidates


def controller_facts(bind, port, lease_seconds, output_path):
    packages = runner.package_inventory()
    return {
        "captured_at_utc": runner.utc_now(),
        "platform": platform.platform(),
        "uname": dict(
            zip(
                ("system", "node", "release", "version", "machine", "processor"),
                platform.uname(),
            )
        ),
        "os_release": runner.read_os_release(),
        "python": sys.version,
        "runner_code_sha256": {
            "remote_runner": runner.sha256_file(__file__),
            "command_runner": runner.sha256_file(runner.__file__),
        },
        "logical_cpu_count": os.cpu_count(),
        "packages": packages,
        "package_count": len(packages),
        "result_transport": "HTTPS with bearer token; controller fsyncs before acknowledgement",
        "bind_address": bind,
        "port": port,
        "base_lease_seconds": lease_seconds,
        "output_path": str(output_path),
        "output_device": Path(output_path).parent.stat().st_dev,
    }


class ControllerState:
    def __init__(
        self,
        args,
        runs,
        source_manifest,
        candidates,
        expected_count,
        skipped_records,
        token,
    ):
        self.args = args
        self.runs = runs
        self.source_manifest = source_manifest
        self.candidates = candidates
        self.expected_count = expected_count
        self.skipped_records = skipped_records
        self.token = token
        self.lock = threading.RLock()
        self.active_by_key = {}
        self.active_by_worker = {}
        self.worker_facts = {}
        self.worker_environment_hashes = {}
        self.worker_latest_environment_hash = {}
        self.attempt_counts = {}
        self.storage_error = None
        self.output = args.output
        self.summary_path = Path(str(self.output) + ".summary.json")
        self.environment_path = Path(str(self.output) + ".environment.json")
        self.attempts_path = Path(str(self.output) + ".attempts.jsonl")

        output_exists = self.output.exists()
        companions_exist = (
            self.summary_path.is_file()
            and self.environment_path.is_file()
            and self.attempts_path.is_file()
        )
        if args.resume:
            if not output_exists or not companions_exist:
                raise ValueError(
                    "--resume requires the results, summary, environment, and attempts files."
                )
            old_summary = json.loads(self.summary_path.read_text(encoding="utf-8"))
            if old_summary.get("source_runs") != source_manifest:
                raise ValueError("Source runs changed since this output was created.")
            self.batch_id = old_summary["execution_batch_id"]
            self.started_at = old_summary["started_at_utc"]
            self.environment = json.loads(
                self.environment_path.read_text(encoding="utf-8")
            )
            for worker_id, snapshots in self.environment.get("workers", {}).items():
                if not isinstance(snapshots, list):
                    continue
                hashes = {
                    snapshot.get("environment_sha256")
                    for snapshot in snapshots
                    if isinstance(snapshot, dict)
                    and isinstance(snapshot.get("environment_sha256"), str)
                }
                if hashes:
                    self.worker_environment_hashes[worker_id] = hashes
                    self.worker_latest_environment_hash[worker_id] = next(
                        snapshot["environment_sha256"]
                        for snapshot in reversed(snapshots)
                        if isinstance(snapshot, dict)
                        and isinstance(snapshot.get("environment_sha256"), str)
                    )
                    last_facts = (
                        snapshots[-1].get("facts")
                        if isinstance(snapshots[-1], dict)
                        else None
                    )
                    if isinstance(last_facts, dict):
                        self.worker_facts[worker_id] = last_facts
            self.result_journal = runner.JsonlJournal(self.output, resume=True)
            self.event_journal = EventJournal(self.attempts_path, resume=True)
        else:
            if (
                output_exists
                or self.summary_path.exists()
                or self.environment_path.exists()
                or self.attempts_path.exists()
            ):
                raise ValueError(
                    "Controller output already exists; choose a new path or pass --resume."
                )
            self.batch_id = str(uuid.uuid4())
            self.started_at = runner.utc_now()
            self.environment = {
                "schema_version": 1,
                "controller": controller_facts(
                    args.bind, args.port, args.lease_seconds, args.output
                ),
                "workers": {},
            }
            self.result_journal = runner.JsonlJournal(self.output)
            self.event_journal = EventJournal(self.attempts_path)
            runner.atomic_json(self.environment_path, self.environment)

        self.completed_keys = set(self.result_journal.completed_keys)
        self.status_counts = {}
        self.result_attempt_ids = {}
        with self.output.open(encoding="utf-8") as source:
            for line in source:
                if not line.strip():
                    continue
                row = json.loads(line)
                status = row.get("execution_status")
                if status:
                    self.status_counts[status] = self.status_counts.get(status, 0) + 1
                key = row.get("result_key")
                if key:
                    self.result_attempt_ids[key] = row.get("worker_lease_id")

        self._recover_attempts()
        self.summary = {
            "schema_version": 1,
            "execution_batch_id": self.batch_id,
            "run_status": "running",
            "started_at_utc": self.started_at,
            "updated_at_utc": runner.utc_now(),
            "source_runs": source_manifest,
            "expected_suggestions": expected_count,
            "skipped_source_records_without_suggestions": skipped_records,
            "attempted_suggestions": len(self.completed_keys),
            "remaining_suggestions": max(0, expected_count - len(self.completed_keys)),
            "execution_status_counts": self.status_counts,
            "results_file": self.output.name,
            "environment_file": self.environment_path.name,
            "attempts_file": self.attempts_path.name,
            "delivery": "worker leases; controller acknowledges after result fsync; retries may re-execute an in-flight command",
            "storage_policy": "append-only controller journal on a separate persistent filesystem",
        }
        self._write_summary()
        if self.is_complete():
            self._mark_completed()

    def _recover_attempts(self):
        latest = {}
        for event in self.event_journal.events:
            key = event.get("result_key")
            if event.get("event") == "claimed" and key:
                latest[event.get("lease_id")] = event
                attempt = event.get("attempt_number", 0)
                self.attempt_counts[key] = max(self.attempt_counts.get(key, 0), attempt)
            elif event.get("event") in TERMINAL_ATTEMPT_EVENTS:
                latest.pop(event.get("lease_id"), None)
        for lease_id, event in list(latest.items()):
            key = event.get("result_key")
            if key in self.completed_keys:
                terminal = "result_already_durable"
            else:
                terminal = "controller_restart"
            self.event_journal.append(
                {
                    "event": terminal,
                    "result_key": key,
                    "lease_id": lease_id,
                    "worker_id": event.get("worker_id"),
                    "attempt_number": event.get("attempt_number"),
                    "recorded_at_utc": runner.utc_now(),
                }
            )

    def _write_summary(self):
        self.summary.update(
            {
                "updated_at_utc": runner.utc_now(),
                "attempted_suggestions": len(self.completed_keys),
                "remaining_suggestions": max(
                    0, self.expected_count - len(self.completed_keys)
                ),
                "execution_status_counts": dict(self.status_counts),
                "registered_workers": sorted(self.worker_facts),
            }
        )
        try:
            runner.atomic_json(self.summary_path, self.summary)
        except OSError as exc:
            self.storage_error = f"{type(exc).__name__}: {exc}"
            raise

    def is_complete(self):
        return len(self.completed_keys) >= self.expected_count

    def _mark_completed(self):
        self.summary.update(
            {"run_status": "completed", "finished_at_utc": runner.utc_now()}
        )
        self._write_summary()

    def register_worker(self, worker_id, environment):
        if not isinstance(worker_id, str) or not WORKER_ID_RE.fullmatch(worker_id):
            raise ValueError(
                "Invalid worker_id; use 1-80 letters, digits, dots, underscores, or hyphens."
            )
        if not isinstance(environment, dict):
            raise TypeError("Worker environment must be a JSON object.")
        digest = runner.sha256_bytes(canonical_json_bytes(environment))
        with self.lock:
            if self.storage_error:
                raise RuntimeError(
                    f"Controller storage is unavailable: {self.storage_error}"
                )
            known_hashes = self.worker_environment_hashes.get(worker_id, set())
            if digest not in known_hashes:
                snapshots = self.environment.setdefault("workers", {}).setdefault(
                    worker_id, []
                )
                snapshots.append(
                    {
                        "registered_at_utc": runner.utc_now(),
                        "environment_sha256": digest,
                        "facts": environment,
                    }
                )
                try:
                    runner.atomic_json(self.environment_path, self.environment)
                except OSError as exc:
                    snapshots.pop()
                    if not snapshots:
                        self.environment["workers"].pop(worker_id, None)
                    self.storage_error = f"{type(exc).__name__}: {exc}"
                    raise RuntimeError(
                        f"Could not persist worker environment: {self.storage_error}"
                    ) from exc
                self.worker_environment_hashes.setdefault(worker_id, set()).add(digest)
                self.worker_latest_environment_hash[worker_id] = digest
                self.worker_facts[worker_id] = environment
                self._write_summary()
            return digest

    def _expire_leases(self):
        now = time.monotonic()
        expired = [
            lease for lease in self.active_by_key.values() if lease["deadline"] <= now
        ]
        for lease in expired:
            self.event_journal.append(
                {
                    "event": "lease_expired",
                    "result_key": lease["result_key"],
                    "lease_id": lease["lease_id"],
                    "worker_id": lease["worker_id"],
                    "attempt_number": lease["attempt_number"],
                    "recorded_at_utc": runner.utc_now(),
                }
            )
            self.active_by_key.pop(lease["result_key"], None)
            if self.active_by_worker.get(lease["worker_id"]) == lease["lease_id"]:
                self.active_by_worker.pop(lease["worker_id"], None)

    def claim(self, worker_id, timeout_seconds):
        if not isinstance(worker_id, str) or not WORKER_ID_RE.fullmatch(worker_id):
            raise ValueError("Invalid worker_id.")
        if worker_id not in self.worker_latest_environment_hash:
            raise ValueError(
                "Worker must register its environment before claiming tasks."
            )
        if (
            not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
            or timeout_seconds > 86400
        ):
            raise ValueError("timeout_seconds must be in the range (0, 86400].")
        with self.lock:
            if self.storage_error:
                raise RuntimeError(
                    f"Controller storage is unavailable: {self.storage_error}"
                )
            self._expire_leases()
            if self.is_complete():
                self._mark_completed()
                return {"state": "complete"}
            if worker_id in self.active_by_worker:
                return {"state": "waiting", "retry_after_seconds": 1}
            for key, candidate in self.candidates.items():
                if key in self.completed_keys or key in self.active_by_key:
                    continue
                attempt_number = self.attempt_counts.get(key, 0) + 1
                lease_id = str(uuid.uuid4())
                duration = max(self.args.lease_seconds, float(timeout_seconds) + 120.0)
                lease = {
                    "result_key": key,
                    "lease_id": lease_id,
                    "worker_id": worker_id,
                    "attempt_number": attempt_number,
                    "environment_sha256": self.worker_latest_environment_hash[
                        worker_id
                    ],
                    "deadline": time.monotonic() + duration,
                }
                self.event_journal.append(
                    {
                        "event": "claimed",
                        "result_key": key,
                        "lease_id": lease_id,
                        "worker_id": worker_id,
                        "attempt_number": attempt_number,
                        "lease_seconds": duration,
                        "recorded_at_utc": runner.utc_now(),
                    }
                )
                self.attempt_counts[key] = attempt_number
                self.active_by_key[key] = lease
                self.active_by_worker[worker_id] = lease_id
                return {
                    "state": "task",
                    "lease_id": lease_id,
                    "attempt_number": attempt_number,
                    "result_key": key,
                    "candidate": candidate,
                }
            return {"state": "waiting", "retry_after_seconds": 1}

    def commit_result(self, worker_id, payload):
        if not isinstance(payload, dict):
            raise TypeError("Result request must be a JSON object.")
        key = payload.get("result_key")
        lease_id = payload.get("lease_id")
        execution = payload.get("execution")
        if (
            not isinstance(key, str)
            or not isinstance(lease_id, str)
            or not isinstance(execution, dict)
        ):
            raise TypeError(
                "Result request must include result_key, lease_id, and execution object."
            )
        status = execution.get("execution_status")
        if not isinstance(status, str) or len(status) > 80:
            raise ValueError("Execution result is missing a valid execution_status.")
        with self.lock:
            if key in self.completed_keys:
                return {"state": "duplicate", "result_key": key}
            if self.storage_error:
                raise RuntimeError(
                    f"Controller storage is unavailable: {self.storage_error}"
                )
            self._expire_leases()
            lease = self.active_by_key.get(key)
            if (
                not lease
                or lease["lease_id"] != lease_id
                or lease["worker_id"] != worker_id
            ):
                return {"state": "stale_lease", "result_key": key}
            candidate = self.candidates.get(key)
            if candidate is None:
                return {"state": "unknown_result_key"}
            env_hash = lease["environment_sha256"]
            execution_fields = {
                name: execution[name]
                for name in (
                    "execution_status",
                    "exit_code",
                    "timed_out",
                    "started_at_utc",
                    "finished_at_utc",
                    "duration_ms",
                    "timeout_seconds",
                    "stdout",
                    "stderr",
                    "workspace_changes",
                    "workspace_changes_truncated",
                    "fixture",
                    "process_usage",
                    "runner_error",
                )
                if name in execution
            }
            row = {
                "schema_version": 1,
                "execution_batch_id": self.batch_id,
                "result_key": key,
                "source_run_file": candidate["source_run_file"],
                "id": candidate["id"],
                "category": candidate["category"],
                "prompt": candidate["prompt"],
                "suggestion_index": candidate["suggestion_index"],
                "source_line_number": candidate["source_line_number"],
                "command": candidate["command"],
                "command_sha256": candidate["command_sha256"],
                "environment_sha256": env_hash,
                "worker_id": worker_id,
                "worker_attempt_number": lease["attempt_number"],
                "worker_lease_id": lease_id,
                "controller_received_at_utc": runner.utc_now(),
                **execution_fields,
            }
            try:
                self.result_journal.append(row)
            except OSError as exc:
                self.storage_error = f"{type(exc).__name__}: {exc}"
                raise RuntimeError(
                    f"Could not durably append result: {self.storage_error}"
                ) from exc
            self.completed_keys.add(key)
            self.result_attempt_ids[key] = lease_id
            self.status_counts[status] = self.status_counts.get(status, 0) + 1
            self.active_by_key.pop(key, None)
            if self.active_by_worker.get(worker_id) == lease_id:
                self.active_by_worker.pop(worker_id, None)
            # The results journal is authoritative. If this secondary event append
            # fails, startup recovery will notice the durable result row.
            self.event_journal.append(
                {
                    "event": "result_committed",
                    "result_key": key,
                    "lease_id": lease_id,
                    "worker_id": worker_id,
                    "attempt_number": lease["attempt_number"],
                    "recorded_at_utc": runner.utc_now(),
                }
            )
            self._write_summary()
            if self.is_complete():
                self._mark_completed()
            return {"state": "committed", "result_key": key}

    def mark_interrupted(self):
        with self.lock:
            if not self.is_complete():
                self.summary.update(
                    {"run_status": "interrupted", "updated_at_utc": runner.utc_now()}
                )
                self._write_summary()

    def close(self):
        self.result_journal.close()
        self.event_journal.close()


class ControllerServer(ThreadingHTTPServer):
    controller_state: ControllerState


class ControllerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def controller_state(self):
        return cast(ControllerServer, self.server).controller_state

    def log_message(self, format, *args):
        sys.stderr.write(f"{self.address_string()} - {format % args}\n")

    def _send_json(self, status_code, value):
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _authorized(self):
        supplied = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not supplied.startswith(prefix):
            return False
        return hmac.compare_digest(
            supplied[len(prefix) :], self.controller_state.token
        )

    def _read_json(self):
        length_text = self.headers.get("Content-Length")
        if not length_text or not length_text.isdigit():
            raise ValueError("A valid Content-Length header is required.")
        length = int(length_text)
        if length > MAX_REQUEST_BYTES:
            raise ValueError(f"Request body exceeds {MAX_REQUEST_BYTES} bytes.")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Request body ended early.")
        try:
            return json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Request body must be valid UTF-8 JSON.") from exc

    def do_GET(self):
        if self.path == "/v1/health":
            state = self.controller_state
            self._send_json(200, {"status": "ok", "complete": state.is_complete()})
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self):
        if self.path not in ("/v1/register", "/v1/claim", "/v1/result"):
            self._send_json(404, {"error": "not_found"})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            payload = self._read_json()
            state = self.controller_state
            if self.path == "/v1/register":
                if not isinstance(payload, dict):
                    raise ValueError("Registration must be a JSON object.")
                digest = state.register_worker(
                    payload.get("worker_id"), payload.get("environment")
                )
                response = {"state": "registered", "environment_sha256": digest}
            elif self.path == "/v1/claim":
                if not isinstance(payload, dict):
                    raise ValueError("Claim request must be a JSON object.")
                response = state.claim(
                    payload.get("worker_id"), payload.get("timeout_seconds")
                )
            else:
                if not isinstance(payload, dict):
                    raise ValueError("Result request must be a JSON object.")
                response = state.commit_result(payload.get("worker_id"), payload)
            code = (
                409
                if response.get("state") in ("stale_lease", "unknown_result_key")
                else 200
            )
            self._send_json(code, response)
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self._send_json(503, {"error": str(exc)})
        except (OSError, json.JSONDecodeError) as exc:
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})


def run_controller(args):
    if args.lease_seconds < 30:
        raise ValueError("--lease-seconds must be at least 30.")
    args.output = args.output.resolve()
    runs_root = args.runs_root.resolve()
    ensure_controller_storage(args, runs_root)
    runs = runner.discover_runs(runs_root, args.run)
    expected_count, skipped_records = runner.validate_sources(runs)
    candidates = load_candidates(runs)
    if len(candidates) != expected_count:
        raise ValueError(
            "Validated suggestion count does not match the candidate queue."
        )
    source_files = runner.source_manifest(runs)
    token = read_token(args.token_file)
    state = ControllerState(
        args, runs, source_files, candidates, expected_count, skipped_records, token
    )

    server = ControllerServer((args.bind, args.port), ControllerHandler)
    server.daemon_threads = True
    server.controller_state = state
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(certfile=str(args.tls_cert), keyfile=str(args.tls_key))
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    print(f"Controller listening on https://{args.bind}:{args.port}", flush=True)
    print(f"Results: {args.output}\nSummary: {state.summary_path}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        state.mark_interrupted()
        print("Controller stopped; committed results remain durable.", file=sys.stderr)
    finally:
        server.server_close()
        state.close()
    return 0


def make_worker_environment(args, bwrap, zsh):
    facts = {
        "role": "worker",
        "captured_at_utc": runner.utc_now(),
        "platform": platform.platform(),
        "uname": dict(
            zip(
                ("system", "node", "release", "version", "machine", "processor"),
                platform.uname(),
            )
        ),
        "os_release": runner.read_os_release(),
        "python": sys.version,
        "runner_code_sha256": {
            "remote_runner": runner.sha256_file(__file__),
            "command_runner": runner.sha256_file(runner.__file__),
        },
        "logical_cpu_count": os.cpu_count(),
        "memory_total_kib": None,
        "packages": runner.package_inventory(),
        "tool_versions": {
            "zsh": runner.command_version("zsh"),
            "git": runner.command_version("git"),
            "bwrap": runner.command_version("bwrap"),
            "systemd-run": runner.command_version("systemd-run"),
        },
        "sandbox": {
            "engine": "bubblewrap in a systemd scope",
            "network": "command network namespace is unshared; supervisor alone uses HTTPS to controller",
            "scratch_root": str(args.scratch_root.resolve()),
            "home_and_credentials": "fresh empty home; host home, credentials, sockets, and environment not mounted",
            "shell": str(zsh),
            "cgroup_limits": {
                "memory_max_bytes": 1024 * 1024 * 1024,
                "tasks_max": 64,
                "cpu_quota": "100%",
            },
        },
        "vm_label": args.vm_label,
        "vm_image_label": args.vm_image,
    }
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                facts["memory_total_kib"] = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        pass
    facts["package_count"] = len(facts["packages"])
    return facts


def worker_ssl_context(ca_cert):
    context = ssl.create_default_context(cafile=str(ca_cert))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def api_request(base_url, path, payload, token, tls_context, timeout):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    request = urllib.request.Request(
        urllib.parse.urljoin(base_url.rstrip("/") + "/", path.lstrip("/")),
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, context=tls_context, timeout=timeout
        ) as response:
            raw = response.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                raise ValueError("Controller response exceeds maximum size.")
            return response.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_REQUEST_BYTES + 1)
        try:
            response = json.loads(raw) if len(raw) <= MAX_REQUEST_BYTES else {}
        except json.JSONDecodeError:
            response = {}
        return exc.code, response


def post_with_retry(base_url, path, payload, token, tls_context, timeout):
    delay = 1.0
    while True:
        try:
            code, response = api_request(
                base_url, path, payload, token, tls_context, timeout
            )
            if code < 500:
                return code, response
            print(
                f"Controller returned HTTP {code}; retrying in {delay:.0f}s.",
                file=sys.stderr,
                flush=True,
            )
        except (
            OSError,
            ssl.SSLError,
            TimeoutError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            print(
                f"Controller unavailable ({type(exc).__name__}); retrying in {delay:.0f}s.",
                file=sys.stderr,
                flush=True,
            )
        time.sleep(delay)
        delay = min(delay * 2, 30.0)


def run_worker(args):
    if not args.controller.startswith("https://"):
        raise ValueError("--controller must use https://.")
    if args.timeout_seconds <= 0:
        raise ValueError("--timeout-seconds must be positive.")
    if not args.scratch_root.is_dir():
        raise ValueError(f"Scratch directory does not exist: {args.scratch_root}")
    if (
        not args.allow_boot_disk_scratch
        and args.scratch_root.stat().st_dev == Path("/").stat().st_dev
    ):
        raise ValueError("Worker scratch must be on a separate disposable filesystem.")
    bwrap = shutil.which("bwrap")
    zsh = shutil.which("zsh")
    systemd_run = shutil.which("systemd-run")
    systemctl = shutil.which("systemctl")
    if not bwrap:
        raise ValueError(
            "bubblewrap (bwrap) is required; commands are never run without it."
        )
    if not zsh:
        raise ValueError("zsh is required to replay the suggestions.")
    if not systemd_run or not systemctl or not Path("/run/systemd/system").is_dir():
        raise ValueError(
            "A systemd system manager is required for per-command resource limits."
        )
    if os.geteuid() != 0:
        raise ValueError(
            "Run the worker with sudo so systemd can enforce resource limits."
        )
    token = read_token(args.token_file)
    tls_context = worker_ssl_context(args.ca_cert)
    environment = make_worker_environment(args, bwrap, zsh)
    registration = {"worker_id": args.worker_id, "environment": environment}
    code, response = post_with_retry(
        args.controller,
        "/v1/register",
        registration,
        token,
        tls_context,
        args.http_timeout,
    )
    if code != 200 or response.get("state") != "registered":
        raise RuntimeError(
            f"Worker registration rejected by controller: HTTP {code} {response}"
        )
    print(f"Registered worker {args.worker_id}.", flush=True)

    while True:
        claim = {"worker_id": args.worker_id, "timeout_seconds": args.timeout_seconds}
        code, response = post_with_retry(
            args.controller, "/v1/claim", claim, token, tls_context, args.http_timeout
        )
        if code != 200:
            print(
                f"Claim rejected: HTTP {code} {response}", file=sys.stderr, flush=True
            )
            time.sleep(2)
            continue
        state = response.get("state")
        if state == "complete":
            print("Controller reports all suggestions complete.", flush=True)
            return 0
        if state == "waiting":
            time.sleep(
                max(0.25, min(float(response.get("retry_after_seconds", 1)), 10.0))
            )
            continue
        if state != "task":
            raise RuntimeError(f"Unexpected claim response: {response}")

        candidate = response.get("candidate")
        if not isinstance(candidate, dict):
            raise TypeError("Controller task candidate is invalid; refusing to execute it.")
        command = candidate.get("command")
        if not isinstance(command, str) or runner.sha256_bytes(
            command.encode("utf-8")
        ) != candidate.get("command_sha256"):
            raise RuntimeError(
                "Controller task command hash is invalid; refusing to execute it."
            )
        key = response.get("result_key")
        lease_id = response.get("lease_id")
        attempt_number = response.get("attempt_number")
        print(
            f"Running {candidate.get('source_run_file')} {candidate.get('id')}#"
            f"{candidate.get('suggestion_index')} attempt {attempt_number}.",
            flush=True,
        )
        try:
            execution = runner.execute_suggestion(
                bwrap,
                systemd_run,
                systemctl,
                zsh,
                args.scratch_root,
                command,
                args.timeout_seconds,
            )
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            execution = {
                "execution_status": "runner_error",
                "exit_code": None,
                "timed_out": False,
                "started_at_utc": runner.utc_now(),
                "finished_at_utc": runner.utc_now(),
                "duration_ms": 0,
                "timeout_seconds": args.timeout_seconds,
                "runner_error": f"{type(exc).__name__}: {exc}",
            }
        result = {
            "worker_id": args.worker_id,
            "lease_id": lease_id,
            "result_key": key,
            "execution": execution,
        }
        while True:
            code, response = post_with_retry(
                args.controller,
                "/v1/result",
                result,
                token,
                tls_context,
                args.http_timeout,
            )
            if code == 200 and response.get("state") in ("committed", "duplicate"):
                print(
                    f"Saved {candidate.get('id')}#{candidate.get('suggestion_index')} "
                    f"({execution.get('execution_status')}).",
                    flush=True,
                )
                break
            if code == 409 and response.get("state") == "stale_lease":
                print(
                    "Lease expired before the result reached the controller; it will be retried.",
                    file=sys.stderr,
                    flush=True,
                )
                break
            print(
                f"Result upload rejected: HTTP {code} {response}; retrying.",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(2)


def make_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="role", required=True)
    controller = subparsers.add_parser(
        "controller", help="serve tasks and persist results"
    )
    controller.add_argument("--runs-root", type=Path, default=runner.DEFAULT_RUNS_ROOT)
    controller.add_argument(
        "--run",
        action="append",
        type=Path,
        help="Run JSONL to include; repeat to select multiple. Defaults to all *.jsonl files.",
    )
    controller.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New results JSONL on a separate persistent filesystem.",
    )
    controller.add_argument(
        "--bind",
        required=True,
        help="Controller private interface address; avoid 0.0.0.0 unless firewall-restricted.",
    )
    controller.add_argument("--port", type=int, default=8443)
    controller.add_argument(
        "--tls-cert",
        type=Path,
        required=True,
        help="TLS certificate whose SAN matches the controller URL used by the worker.",
    )
    controller.add_argument("--tls-key", type=Path, required=True)
    controller.add_argument(
        "--token-file",
        type=Path,
        required=True,
        help="Shared bearer token file with mode 0600.",
    )
    controller.add_argument(
        "--lease-seconds",
        type=float,
        default=300,
        help="Base worker lease; extended to timeout+120 seconds if needed.",
    )
    controller.add_argument("--resume", action="store_true")

    worker = subparsers.add_parser(
        "worker", help="execute leased tasks and upload results"
    )
    worker.add_argument(
        "--controller",
        required=True,
        help="HTTPS URL for the controller private address or DNS name.",
    )
    worker.add_argument(
        "--worker-id",
        required=True,
        help="Stable worker label using letters, digits, dot, underscore, or hyphen.",
    )
    worker.add_argument(
        "--scratch-root",
        type=Path,
        required=True,
        help="Disposable scratch mount, separate from the VM boot filesystem.",
    )
    worker.add_argument("--token-file", type=Path, required=True)
    worker.add_argument(
        "--ca-cert",
        type=Path,
        required=True,
        help="CA certificate used to verify the controller TLS certificate.",
    )
    worker.add_argument("--timeout-seconds", type=float, default=15)
    worker.add_argument("--http-timeout", type=float, default=30)
    worker.add_argument("--vm-label")
    worker.add_argument("--vm-image")
    worker.add_argument("--allow-boot-disk-scratch", action="store_true")
    return parser


def main():
    parser = make_parser()
    args = parser.parse_args()
    if args.role == "controller":
        if not (1 <= args.port <= 65535):
            parser.error("--port must be between 1 and 65535.")
        return run_controller(args)
    return run_worker(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Remote command runner error: {exc}", file=sys.stderr)
        sys.exit(2)
