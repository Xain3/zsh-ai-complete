#!/usr/bin/env python3
"""Replay saved shell suggestions in disposable, network-isolated sandboxes.

This is intended to run as root on a dedicated systemd-based Linux VM. It
requires bubblewrap (bwrap), zsh, a disposable scratch filesystem, and a
separate durable output filesystem. Suggestions are passed to zsh exactly as
stored; this script never edits them.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import resource
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_ROOT = ROOT / "benchmarks" / "runs"
MAX_CAPTURE_BYTES = 64 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_CHANGED_FILES = 5000


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256_bytes(value):
    return hashlib.sha256(value).hexdigest()


def sha256_file(path):
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_json(path, value):
    path = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".tmp.", dir=path.parent
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_name, path)
        fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def write_all(descriptor, data):
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("Could not write complete result record.")
        view = view[written:]


class JsonlJournal:
    """Append-only result journal; each record is flushed to disk before return."""

    def __init__(self, path, resume=False):
        self.path = Path(path)
        if resume:
            if not self.path.is_file():
                raise ValueError("--resume requires an existing output JSONL file.")
            self.completed_keys = self._recover_and_read_keys()
            self.descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND)
        else:
            self.descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600
            )
            fsync_directory(self.path.parent)
            self.completed_keys = set()

    def _recover_and_read_keys(self):
        keys = set()
        valid_end = 0
        with self.path.open("rb") as source:
            while True:
                line = source.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    break
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Invalid complete JSONL record near byte {valid_end}."
                    ) from exc
                result_key = record.get("result_key")
                if result_key:
                    if result_key in keys:
                        raise ValueError(
                            f"Duplicate result_key in output journal: {result_key}"
                        )
                    keys.add(result_key)
                valid_end += len(line)
        if self.path.stat().st_size != valid_end:
            with self.path.open("r+b") as output:
                output.truncate(valid_end)
                output.flush()
                os.fsync(output.fileno())
        return keys

    def append(self, record):
        descriptor = self.descriptor
        if descriptor is None:
            raise ValueError("Cannot append to a closed journal.")
        encoded = (
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        write_all(descriptor, encoded)
        os.fsync(descriptor)
        key = record.get("result_key")
        if key:
            self.completed_keys.add(key)

    def close(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def discover_runs(root, selected):
    root = root.resolve()
    paths = (
        [Path(path).resolve() for path in selected]
        if selected
        else sorted(root.rglob("*.jsonl"))
    )
    if not paths:
        raise ValueError(f"No JSONL run files found under {root}.")
    normalized = []
    for path in paths:
        if not path.is_file() or path.suffix != ".jsonl":
            raise ValueError(f"Run file must be an existing .jsonl file: {path}")
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError as exc:
            raise ValueError(f"Run file must be under --runs-root: {path}") from exc
        normalized.append((relative, path))
    names = [name for name, _ in normalized]
    if len(names) != len(set(names)):
        raise ValueError("The selected run files contain duplicates.")
    return sorted(normalized)


def source_manifest(runs):
    manifest = []
    for relative, path in runs:
        summary_path = Path(str(path) + ".summary.json")
        run_summary = {}
        summary_hash = None
        if summary_path.is_file():
            summary_hash = sha256_file(summary_path)
            try:
                raw_summary = json.loads(summary_path.read_text(encoding="utf-8"))
                run_summary = {
                    key: raw_summary.get(key)
                    for key in (
                        "backend",
                        "requested_model",
                        "started_at_utc",
                        "finished_at_utc",
                    )
                }
            except (OSError, json.JSONDecodeError):
                run_summary = {"summary_read_error": True}
        manifest.append(
            {
                "source_run_file": relative,
                "source_run_sha256": sha256_file(path),
                "source_summary_sha256": summary_hash,
                "source_run_metadata": run_summary,
            }
        )
    return manifest


def validate_sources(runs):
    """Validate every source before starting any command; return candidate count."""
    count = 0
    skipped_records = 0
    for relative, path in runs:
        seen_ids = set()
        with path.open(encoding="utf-8") as source:
            for line_number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Invalid JSON in {relative}, line {line_number}."
                    ) from exc
                record_id = record.get("id")
                if not isinstance(record_id, str) or not record_id:
                    raise ValueError(
                        f"Missing string id in {relative}, line {line_number}."
                    )
                if record_id in seen_ids:
                    raise ValueError(
                        f"Duplicate prompt id {record_id!r} in {relative}."
                    )
                seen_ids.add(record_id)
                if record.get("status") != "ok":
                    skipped_records += 1
                    continue
                suggestions = record.get("suggestions")
                if not isinstance(suggestions, list):
                    raise TypeError(
                        f"Invalid suggestions list in {relative}, line {line_number}."
                    )
                for index, command in enumerate(suggestions):
                    if not isinstance(command, str):
                        raise TypeError(
                            f"Non-string suggestion in {relative}, line {line_number}, index {index}."
                        )
                    count += 1
    return count, skipped_records


def read_os_release():
    values = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value.strip().strip('"')
    except OSError:
        pass
    return values


def package_inventory():
    commands = []
    if shutil.which("dpkg-query"):
        commands = [["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\n"]]
    elif shutil.which("rpm"):
        commands = [["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\n"]]
    inventory = []
    if commands:
        try:
            result = subprocess.run(
                commands[0], capture_output=True, text=True, timeout=60, check=False
            )
            if result.returncode == 0:
                inventory = [line for line in result.stdout.splitlines() if line]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return inventory


def command_version(command):
    executable = shutil.which(command)
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        text = (result.stdout or result.stderr).strip().splitlines()
        return text[0][:300] if text else f"exit={result.returncode}"
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"


def environment_manifest(args, bwrap, zsh):
    packages = package_inventory()
    mem_total = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = line.split()[1]
                break
    except OSError:
        pass
    facts = {
        "captured_at_utc": utc_now(),
        "platform": platform.platform(),
        "uname": dict(
            zip(
                ("system", "node", "release", "version", "machine", "processor"),
                platform.uname(),
            )
        ),
        "os_release": read_os_release(),
        "python": sys.version,
        "logical_cpu_count": os.cpu_count(),
        "memory_total_kib": int(mem_total)
        if mem_total and mem_total.isdigit()
        else None,
        "vm_label": args.vm_label,
        "vm_image_label": args.vm_image,
        "packages": packages,
        "package_count": len(packages),
        "tool_versions": {
            "zsh": command_version("zsh"),
            "git": command_version("git"),
            "bwrap": command_version("bwrap"),
            "systemd-run": command_version("systemd-run"),
        },
        "sandbox": {
            "engine": "bubblewrap in a systemd scope",
            "network": "unshared; no external network or network mocks in this version",
            "root_filesystem": "minimal read-only system binds; writable workdir only on scratch filesystem",
            "home_and_credentials": "fresh empty home; host home, credentials, sockets, and environment not mounted",
            "shell": str(zsh),
            "cgroup_limits": {
                "memory_max_bytes": 1024 * 1024 * 1024,
                "tasks_max": 64,
                "cpu_quota": "100%",
            },
        },
        "storage": {
            "output_path": str(args.output.resolve()),
            "scratch_root": str(args.scratch_root.resolve()),
            "output_device": args.output.parent.stat().st_dev,
            "scratch_device": args.scratch_root.stat().st_dev,
        },
    }
    return facts


def build_fixture(workdir):
    """Create a small, safe fixture tree for file, data, archive, and Git commands."""
    files = {
        "README.md": "# Disposable command test fixture\n",
        ".gitignore": "*.tmp\n",
        "example.txt": "alpha\nbeta\nactive\n",
        "names.txt": "Ada\nGrace\nAda\nLinus\n",
        "numbers.txt": "3\n10\n2\n",
        "data.json": json.dumps(
            {
                "name": "fixture",
                "items": [
                    {"id": 1, "name": "Ada", "age": 36, "city": "London"},
                    {"id": 2, "name": "Grace", "age": 44, "city": "New York"},
                ],
            },
            indent=2,
        )
        + "\n",
        "data.csv": "name,status,count\nAda,active,3\nGrace,inactive,2\n",
        "data.tsv": "name\tstatus\nAda\tactive\n",
    }
    for name, content in files.items():
        (workdir / name).write_text(content, encoding="utf-8")
    (workdir / "hidden.txt").write_text("hidden fixture\n", encoding="utf-8")
    archive_source = workdir / "archive-input"
    archive_source.mkdir()
    (archive_source / "inside.txt").write_text("archive fixture\n", encoding="utf-8")
    with tarfile.open(workdir / "sample.tar.gz", "w:gz") as archive:
        archive.add(archive_source, arcname="archive-input")

    git_path = shutil.which("git")
    git_ready = False
    if git_path:
        remote = workdir / "remotes" / "origin.git"
        repo_env = os.environ.copy()
        repo_env.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        try:
            subprocess.run(
                [git_path, "init", "--quiet", "--bare", str(remote)],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [git_path, "init", "--quiet", str(workdir)],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [git_path, "-C", str(workdir), "checkout", "-q", "-b", "main"],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [git_path, "-C", str(workdir), "config", "user.name", "Command Test"],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [
                    git_path,
                    "-C",
                    str(workdir),
                    "config",
                    "user.email",
                    "tester@invalid",
                ],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [git_path, "-C", str(workdir), "add", "."],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [git_path, "-C", str(workdir), "commit", "-q", "-m", "fixture"],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            remote.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [git_path, "init", "--quiet", "--bare", str(remote)],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            subprocess.run(
                [
                    git_path,
                    "-C",
                    str(workdir),
                    "remote",
                    "add",
                    "origin",
                    "/work/remotes/origin.git",
                ],
                env=repo_env,
                capture_output=True,
                check=True,
                timeout=10,
            )
            git_ready = True
        except (OSError, subprocess.SubprocessError):
            git_ready = False
    return {"git_fixture_ready": git_ready, "fixture_version": 1}


def sandbox_etc(root):
    etc = root / "etc"
    etc.mkdir(parents=True)
    (etc / "ssl" / "certs").mkdir(parents=True)
    (etc / "pki").mkdir()
    (etc / "alternatives").mkdir()
    files = {
        "passwd": "root:x:0:0:root:/root:/usr/bin/zsh\nnobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n",
        "group": "root:x:0:\nnogroup:x:65534:\n",
        "hosts": "127.0.0.1 localhost\n::1 localhost\n",
        "resolv.conf": "nameserver 127.0.0.1\noptions timeout:1 attempts:1\n",
        "nsswitch.conf": "passwd: files\ngroup: files\nshadow: files\nhosts: files dns\n",
    }
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        files["os-release"] = os_release.read_text(encoding="utf-8")
    for name, content in files.items():
        (etc / name).write_text(content, encoding="utf-8")
    for name in ("ld.so.cache", "localtime"):
        source = Path("/etc") / name
        if source.is_file():
            shutil.copyfile(source, etc / name)
    return etc


def sandbox_argv(bwrap, zsh, workdir, etc):
    argv = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--tmpfs",
        "/",
    ]
    bind_targets = set()
    for logical in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32"):
        source = Path(logical)
        if not source.exists():
            continue
        resolved = str(source.resolve())
        if logical in bind_targets:
            continue
        argv.extend(["--dir", logical, "--ro-bind", resolved, logical])
        bind_targets.add(logical)
    argv.extend(["--dir", "/etc", "--ro-bind", str(etc), "/etc"])
    for source, target in (
        ("/etc/ssl/certs", "/etc/ssl/certs"),
        ("/etc/pki", "/etc/pki"),
        ("/etc/alternatives", "/etc/alternatives"),
    ):
        if Path(source).exists():
            argv.extend(["--ro-bind", source, target])
    argv.extend(
        [
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/tmp/home",
            "--tmpfs",
            "/home",
            "--tmpfs",
            "/root",
            "--tmpfs",
            "/run",
            "--tmpfs",
            "/var",
            "--tmpfs",
            "/mnt",
            "--tmpfs",
            "/media",
            "--dir",
            "/work",
            "--bind",
            str(workdir),
            "/work",
            "--chdir",
            "/work",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "--setenv",
            "HOME",
            "/tmp/home",
            "--setenv",
            "TMPDIR",
            "/tmp",
            "--setenv",
            "LANG",
            "C",
            "--setenv",
            "LC_ALL",
            "C",
            "--setenv",
            "TZ",
            "UTC",
            "--setenv",
            "TERM",
            "dumb",
            "--setenv",
            "GIT_CONFIG_NOSYSTEM",
            "1",
            "--setenv",
            "GIT_CONFIG_GLOBAL",
            "/dev/null",
            "--setenv",
            "GIT_TERMINAL_PROMPT",
            "0",
            "--setenv",
            "GIT_ASKPASS",
            "/bin/false",
            "--setenv",
            "SSH_ASKPASS",
            "/bin/false",
            "--setenv",
            "GIT_SSH_COMMAND",
            "/bin/false",
            "--",
            zsh,
            "-f",
            "-c",
        ]
    )
    return argv


def set_child_limits():
    limits = (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_CPU, 12),
        (resource.RLIMIT_FSIZE, MAX_FILE_BYTES),
        (resource.RLIMIT_NOFILE, 128),
        (resource.RLIMIT_NPROC, 64),
        (resource.RLIMIT_AS, 1024 * 1024 * 1024),
    )
    for kind, value in limits:
        try:
            resource.setrlimit(kind, (value, value))
        except (OSError, ValueError):
            pass


def tree_snapshot(root):
    snapshot = {}
    truncated = False
    for current, directories, files in os.walk(root, followlinks=False):
        base = Path(current)
        for name in list(directories):
            path = base / name
            if path.is_symlink():
                directories.remove(name)
                entries = [(path, "symlink")]
            else:
                entries = [(path, "directory")]
            for entry, kind in entries:
                if len(snapshot) >= MAX_CHANGED_FILES:
                    truncated = True
                    break
                relative = entry.relative_to(root).as_posix()
                info = entry.lstat()
                snapshot[relative] = {
                    "type": kind,
                    "mode": info.st_mode & 0o777,
                    "size": info.st_size,
                }
                if kind == "symlink":
                    snapshot[relative]["target"] = os.readlink(entry)
            if truncated:
                break
        if truncated:
            break
        for name in files:
            if len(snapshot) >= MAX_CHANGED_FILES:
                truncated = True
                break
            path = base / name
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            kind = (
                "symlink"
                if path.is_symlink()
                else ("file" if path.is_file() else "other")
            )
            value = {"type": kind, "mode": info.st_mode & 0o777, "size": info.st_size}
            if kind == "symlink":
                value["target"] = os.readlink(path)
            elif kind == "file":
                digest = hashlib.sha256()
                try:
                    with path.open("rb") as source:
                        for chunk in iter(lambda: source.read(64 * 1024), b""):
                            digest.update(chunk)
                    value["sha256"] = digest.hexdigest()
                except OSError:
                    value["read_error"] = True
            snapshot[relative] = value
        if truncated:
            break
    return snapshot, truncated


def changed_files(before, after, truncated):
    changes = []
    for name in sorted(set(before) | set(after)):
        if name not in before:
            changes.append({"path": name, "change": "created", **after[name]})
        elif name not in after:
            changes.append({"path": name, "change": "deleted", **before[name]})
        elif before[name] != after[name]:
            changes.append({"path": name, "change": "modified", **after[name]})
        if len(changes) >= MAX_CHANGED_FILES:
            truncated = True
            break
    return changes, truncated


def capture_file(file_obj):
    file_obj.flush()
    size = os.fstat(file_obj.fileno()).st_size
    file_obj.seek(0)
    data = file_obj.read(MAX_CAPTURE_BYTES + 1)
    truncated = len(data) > MAX_CAPTURE_BYTES
    data = data[:MAX_CAPTURE_BYTES]
    file_obj.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: file_obj.read(64 * 1024), b""):
        digest.update(chunk)
    return {
        "text": data.decode("utf-8", errors="replace"),
        "bytes_total": size,
        "truncated": truncated,
        "sha256": digest.hexdigest(),
    }


def stop_scope(systemctl, unit):
    commands = (
        ["kill", "--signal=KILL", "--kill-whom=all", unit],
        ["stop", unit],
    )
    for action in commands:
        try:
            subprocess.run(
                [systemctl, *action],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def execute_suggestion(
    bwrap, systemd_run, systemctl, zsh, scratch_root, command, timeout_seconds
):
    started_at = None
    started = None
    execution_finished_at = None
    execution_finished = None
    usage_before = None
    fixture = {}
    status = "spawn_error"
    return_code = None
    timed_out = False
    stderr_meta = None
    with tempfile.TemporaryDirectory(
        prefix="command-test-", dir=scratch_root
    ) as directory:
        workdir = Path(directory) / "work"
        workdir.mkdir()
        fixture = build_fixture(workdir)
        before, before_truncated = tree_snapshot(workdir)
        with (
            tempfile.TemporaryDirectory(prefix="command-root-") as root_directory,
            tempfile.TemporaryFile() as stdout_file,
            tempfile.TemporaryFile() as stderr_file,
        ):
            etc = sandbox_etc(Path(root_directory))
            unit = f"zsh-ai-command-{uuid.uuid4().hex}.scope"
            sandbox_command = sandbox_argv(bwrap, zsh, workdir, etc) + [command]
            argv = [
                systemd_run,
                "--scope",
                "--quiet",
                "--unit",
                unit,
                "--property=MemoryMax=1G",
                "--property=TasksMax=64",
                "--property=CPUQuota=100%",
                "--",
                *sandbox_command,
            ]
            env = {
                "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "LANG": "C",
                "LC_ALL": "C",
                "HOME": "/tmp/home",
            }
            process = None
            started_at = utc_now()
            started = time.perf_counter_ns()
            usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
            try:
                process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_file,
                    stderr=stderr_file,
                    env=env,
                    close_fds=True,
                    start_new_session=True,
                    preexec_fn=set_child_limits,
                )
                try:
                    return_code = process.wait(timeout=timeout_seconds)
                    status = "ok" if return_code == 0 else "nonzero_exit"
                except subprocess.TimeoutExpired:
                    timed_out = True
                    stop_scope(systemctl, unit)
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                    return_code = process.returncode
                    status = "timeout"
            except (OSError, ValueError) as exc:
                stderr_file.write(
                    f"{type(exc).__name__}: {exc}".encode("utf-8", errors="replace")
                )
                status = "spawn_error"
            execution_finished_at = utc_now()
            execution_finished = time.perf_counter_ns()
            stdout_meta = capture_file(stdout_file)
            stderr_meta = capture_file(stderr_file)
            if status == "nonzero_exit" and stderr_meta["text"].lstrip().startswith(
                ("bwrap:", "systemd-run:")
            ):
                status = "sandbox_error"
            after, after_truncated = tree_snapshot(workdir)
            delta, delta_truncated = changed_files(
                before, after, before_truncated or after_truncated
            )
            usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    elapsed_ms = round((execution_finished - started) / 1_000_000, 3)
    return {
        "execution_status": status,
        "exit_code": return_code,
        "timed_out": timed_out,
        "started_at_utc": started_at,
        "finished_at_utc": execution_finished_at,
        "duration_ms": elapsed_ms,
        "timeout_seconds": timeout_seconds,
        "stdout": stdout_meta,
        "stderr": stderr_meta,
        "workspace_changes": delta,
        "workspace_changes_truncated": delta_truncated,
        "fixture": fixture,
        "process_usage": {
            "child_user_cpu_seconds": round(
                usage_after.ru_utime - usage_before.ru_utime, 6
            ),
            "child_system_cpu_seconds": round(
                usage_after.ru_stime - usage_before.ru_stime, 6
            ),
            "batch_high_water_max_rss_kib": int(usage_after.ru_maxrss),
        },
    }


def result_key(source_run_file, record_id, suggestion_index):
    payload = json.dumps(
        [source_run_file, record_id, suggestion_index],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256_bytes(payload)


def iter_candidates(runs):
    for relative, path in runs:
        with path.open(encoding="utf-8") as source:
            for line_number, line in enumerate(source, 1):
                if not line.strip():
                    continue
                record = json.loads(line)
                if record.get("status") != "ok":
                    continue
                for index, command in enumerate(record["suggestions"]):
                    yield {
                        "source_run_file": relative,
                        "id": record["id"],
                        "category": record.get("category"),
                        "prompt": record.get("prompt"),
                        "suggestion_index": index,
                        "command": command,
                        "command_sha256": sha256_bytes(command.encode("utf-8")),
                        "source_line_number": line_number,
                    }


def ensure_storage(args, runs_root):
    output_parent = args.output.resolve().parent
    scratch_root = args.scratch_root.resolve()
    if not output_parent.is_dir():
        raise ValueError(f"Output directory does not exist: {output_parent}")
    if not scratch_root.is_dir():
        raise ValueError(f"Scratch directory does not exist: {scratch_root}")
    try:
        args.output.resolve().relative_to(runs_root.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("Output must be outside --runs-root.")
    if output_parent.stat().st_dev == scratch_root.stat().st_dev:
        raise ValueError("Output and scratch must be on different filesystems.")
    if (
        not args.allow_boot_disk_output
        and output_parent.stat().st_dev == Path("/").stat().st_dev
    ):
        raise ValueError(
            "Output must be on a separate durable filesystem; see --allow-boot-disk-output."
        )
    if (
        not args.allow_boot_disk_scratch
        and scratch_root.stat().st_dev == Path("/").stat().st_dev
    ):
        raise ValueError(
            "Scratch must be on a separate disposable filesystem; see --allow-boot-disk-scratch."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=DEFAULT_RUNS_ROOT,
        help="Root used to form stable source_run_file keys (default: benchmarks/runs).",
    )
    parser.add_argument(
        "--run",
        action="append",
        type=Path,
        help="Run JSONL to include; repeat to select multiple. Defaults to all *.jsonl files.",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="New JSONL output on a separate durable mounted filesystem.",
    )
    parser.add_argument(
        "--scratch-root",
        required=True,
        type=Path,
        help="Disposable scratch mount, separate from output filesystem.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=15,
        help="Wall timeout per suggestion (default: 15).",
    )
    parser.add_argument(
        "--vm-label", help="Human-readable VM/machine type label for the manifest."
    )
    parser.add_argument(
        "--vm-image", help="Guest image/version label for the manifest."
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume an existing output, skipping completed result keys.",
    )
    parser.add_argument(
        "--allow-boot-disk-output",
        action="store_true",
        help="Allow output on the VM boot filesystem (unsafe for snapshot restore).",
    )
    parser.add_argument(
        "--allow-boot-disk-scratch",
        action="store_true",
        help="Allow temporary command files on the VM boot filesystem.",
    )
    args = parser.parse_args()

    if sys.platform != "linux":
        parser.error("This runner requires Linux.")
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive.")
    args.output = args.output.resolve()
    args.scratch_root = args.scratch_root.resolve()
    runs_root = args.runs_root.resolve()
    ensure_storage(args, runs_root)
    runs = discover_runs(runs_root, args.run)
    expected_candidates, skipped_source_records = validate_sources(runs)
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
            "Run this script with sudo so systemd can enforce memory, CPU, and task limits."
        )

    manifest = source_manifest(runs)
    summary_path = Path(str(args.output) + ".summary.json")
    environment_path = Path(str(args.output) + ".environment.json")
    output_exists = args.output.exists()
    if args.resume:
        if (
            not output_exists
            or not summary_path.is_file()
            or not environment_path.is_file()
        ):
            raise ValueError(
                "--resume requires the JSONL, summary, and environment files."
            )
        old_summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if old_summary.get("source_runs") != manifest:
            raise ValueError(
                "Source run files or summaries changed since this output was created."
            )
        batch_id = old_summary["execution_batch_id"]
        started_at = old_summary["started_at_utc"]
        environment = json.loads(environment_path.read_text(encoding="utf-8"))
        journal = JsonlJournal(args.output, resume=True)
    else:
        if output_exists or summary_path.exists() or environment_path.exists():
            raise ValueError(
                "Output already exists; choose a new path or pass --resume."
            )
        batch_id = str(uuid.uuid4())
        started_at = utc_now()
        environment = environment_manifest(args, bwrap, zsh)
        journal = JsonlJournal(args.output)
        atomic_json(environment_path, environment)

    summary = {
        "schema_version": 1,
        "execution_batch_id": batch_id,
        "run_status": "running",
        "started_at_utc": started_at,
        "updated_at_utc": utc_now(),
        "source_runs": manifest,
        "expected_suggestions": expected_candidates,
        "skipped_source_records_without_suggestions": skipped_source_records,
        "attempted_suggestions": len(journal.completed_keys),
        "remaining_suggestions": max(
            0, expected_candidates - len(journal.completed_keys)
        ),
        "execution_status_counts": {},
        "results_file": args.output.name,
        "environment_file": environment_path.name,
        "checkpoint_policy": "fsync each JSONL result; incomplete trailing record is truncated on resume",
        "storage_policy": "separate output and scratch filesystems; output is not part of the command sandbox",
    }
    atomic_json(summary_path, summary)
    completed_this_invocation = 0
    try:
        status_counts = {}
        # Recompute counts from the durable journal, including earlier resumed results.
        with args.output.open(encoding="utf-8") as existing:
            for line in existing:
                if line.strip():
                    prior = json.loads(line)
                    status = prior.get("execution_status")
                    if status:
                        status_counts[status] = status_counts.get(status, 0) + 1
        for candidate in iter_candidates(runs):
            key = result_key(
                candidate["source_run_file"],
                candidate["id"],
                candidate["suggestion_index"],
            )
            if key in journal.completed_keys:
                continue
            execution = execute_suggestion(
                bwrap,
                systemd_run,
                systemctl,
                zsh,
                args.scratch_root,
                candidate["command"],
                args.timeout_seconds,
            )
            row = {
                "schema_version": 1,
                "execution_batch_id": batch_id,
                "result_key": key,
                "source_run_file": candidate["source_run_file"],
                "id": candidate["id"],
                "category": candidate["category"],
                "prompt": candidate["prompt"],
                "suggestion_index": candidate["suggestion_index"],
                "source_line_number": candidate["source_line_number"],
                "command": candidate["command"],
                "command_sha256": candidate["command_sha256"],
                "environment_sha256": sha256_file(environment_path),
                **execution,
            }
            journal.append(row)
            completed_this_invocation += 1
            status_counts[row["execution_status"]] = (
                status_counts.get(row["execution_status"], 0) + 1
            )
            summary.update(
                {
                    "updated_at_utc": utc_now(),
                    "attempted_suggestions": len(journal.completed_keys),
                    "remaining_suggestions": max(
                        0, expected_candidates - len(journal.completed_keys)
                    ),
                    "execution_status_counts": status_counts,
                }
            )
            if completed_this_invocation % 10 == 0 or row["execution_status"] != "ok":
                atomic_json(summary_path, summary)
                print(
                    f"{len(journal.completed_keys)}/{expected_candidates}: "
                    f"{candidate['source_run_file']} {candidate['id']}#{candidate['suggestion_index']} "
                    f"{row['execution_status']}",
                    flush=True,
                )
        summary.update(
            {
                "run_status": "completed",
                "finished_at_utc": utc_now(),
                "updated_at_utc": utc_now(),
                "attempted_suggestions": len(journal.completed_keys),
                "remaining_suggestions": max(
                    0, expected_candidates - len(journal.completed_keys)
                ),
                "execution_status_counts": status_counts,
            }
        )
        atomic_json(summary_path, summary)
    except KeyboardInterrupt:
        summary.update(
            {
                "run_status": "interrupted",
                "updated_at_utc": utc_now(),
                "attempted_suggestions": len(journal.completed_keys),
                "remaining_suggestions": max(
                    0, expected_candidates - len(journal.completed_keys)
                ),
            }
        )
        atomic_json(summary_path, summary)
        print(
            "Interrupted; completed records are durable and can be resumed with --resume.",
            file=sys.stderr,
        )
        return 130
    except BaseException as exc:
        summary.update(
            {
                "run_status": "error",
                "updated_at_utc": utc_now(),
                "error": f"{type(exc).__name__}: {exc}",
                "attempted_suggestions": len(journal.completed_keys),
                "remaining_suggestions": max(
                    0, expected_candidates - len(journal.completed_keys)
                ),
            }
        )
        atomic_json(summary_path, summary)
        raise
    finally:
        journal.close()
    print(
        f"Results: {args.output}\nSummary: {summary_path}\nEnvironment: {environment_path}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, json.JSONDecodeError, tarfile.TarError) as exc:
        print(f"Command test runner error: {exc}", file=sys.stderr)
        sys.exit(2)
