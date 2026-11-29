#!/usr/bin/env python3
"""Run synthetic prompts through the actual completion request helper."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import random
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / 'benchmarks' / 'prompts.json'


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_cases():
    raw = DATASET.read_bytes()
    groups = json.loads(raw)
    cases = [{'id': f'{group["category"]}-{index:02d}', 'category': group['category'],
              'prompt': prompt}
             for group in groups for index, prompt in enumerate(group['prompts'], 1)]
    if len(cases) != 150 or len({case['id'] for case in cases}) != 150:
        raise ValueError('The benchmark dataset must contain exactly 150 unique cases.')
    return raw, cases


def sample_cases(cases, per_category, seed):
    if per_category is None:
        return cases
    if per_category < 1:
        raise ValueError('--sample-per-category must be positive.')
    groups = {}
    for case in cases:
        groups.setdefault(case['category'], []).append(case)
    if any(len(group) < per_category for group in groups.values()):
        raise ValueError('The sample size exceeds a category size.')
    chooser = random.Random(seed)
    selected = []
    for group in groups.values():
        selected.extend(sorted(chooser.sample(group, per_category), key=lambda case: case['id']))
    return selected


def ollama_model_id(model):
    try:
        result = subprocess.run(['ollama', 'list'], capture_output=True, text=True,
                                timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'Could not query Ollama models: {type(exc).__name__}.') from exc
    if result.returncode != 0:
        raise ValueError(f'Could not query Ollama models: {result.stderr.strip()[:300]}')
    for line in result.stdout.splitlines()[1:]:
        fields = line.split()
        if fields and fields[0] == model:
            return fields[1] if len(fields) > 1 else ''
    raise ValueError(f'Ollama model is not installed: {model}')


def loaded_ollama_models():
    try:
        result = subprocess.run(['ollama', 'ps'], capture_output=True, text=True,
                                timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'Could not inspect loaded Ollama models: {type(exc).__name__}.') from exc
    if result.returncode != 0:
        raise ValueError(f'Could not inspect loaded Ollama models: {result.stderr.strip()[:300]}')
    return {line.split()[0] for line in result.stdout.splitlines()[1:] if line.split()}


def ensure_model_unloaded(model):
    if model not in loaded_ollama_models():
        return False
    try:
        result = subprocess.run(['ollama', 'stop', model], capture_output=True, text=True,
                                timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'Could not unload Ollama model {model}: {type(exc).__name__}.') from exc
    if result.returncode != 0:
        raise ValueError(f'Could not unload Ollama model {model}: {result.stderr.strip()[:300]}')
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if model not in loaded_ollama_models():
            return True
        time.sleep(0.25)
    raise ValueError(f'Ollama model remained loaded after stop: {model}')


def safe_endpoint(url):
    """Keep endpoint routing details while removing URL credentials and secret query values."""
    parts = urlsplit(url)
    hostname = parts.hostname or ''
    if ':' in hostname and not hostname.startswith('['):
        hostname = f'[{hostname}]'
    if parts.port:
        hostname = f'{hostname}:{parts.port}'
    query = [(key, 'REDACTED' if any(secret in key.lower()
                                    for secret in ('key', 'token', 'secret', 'password', 'auth'))
              else value) for key, value in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit((parts.scheme, hostname, parts.path, urlencode(query), ''))


def run_metadata(backend, provider):
    command_argv = [sys.executable, *sys.argv]
    parameters = {'model': provider['model'], 'stream': False}
    for key in ('think', 'keep_alive'):
        if key in provider:
            parameters[key] = provider[key]
    return {
        'command': {
            'argv': command_argv,
            'shell': shlex.join(command_argv),
            'working_directory': str(Path.cwd()),
            'environment': {
                'ZSH_AI_BENCH_OPENAI': os.environ.get('ZSH_AI_BENCH_OPENAI', '0'),
                'OPENAI_API_KEY': 'set; value omitted' if os.environ.get('OPENAI_API_KEY') else 'unset',
            },
        },
        'model_call': {
            'backend': backend,
            'endpoint': safe_endpoint(provider['url']),
            'request_timeout_seconds': 30,
            'body_parameters': parameters,
            'system_message': provider['system_message'],
            'user_prompt_source': 'prompt field in each JSONL result record',
            'response_path': provider['output_path'],
            'credentials_recorded': False,
        },
    }


def choose_backend():
    switch = os.environ.get('ZSH_AI_BENCH_OPENAI', '0')
    if switch not in ('0', '1'):
        raise ValueError('ZSH_AI_BENCH_OPENAI must be 0 or 1.')
    if switch == '1':
        token = os.environ.get('OPENAI_API_KEY', '').strip()
        if not token:
            raise ValueError('OPENAI_API_KEY is required when ZSH_AI_BENCH_OPENAI=1.')
        return 'openai', 'gpt-6-luna', token
    return 'ollama', 'qwen2.5-coder:7b', ''


def run_case(case, config, selection):
    env = os.environ.copy()
    env.pop('OPENAI_API_KEY', None)
    env['FZF_QUERY'] = case['prompt']
    started = time.perf_counter()
    try:
        result = subprocess.run(['bash', str(ROOT / 'request.sh'), str(config), str(selection)],
            env=env, capture_output=True, text=True, timeout=40, check=False)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        suggestions = result.stdout.splitlines()
        status = 'ok' if result.returncode == 0 and suggestions else 'error'
        # Curl errors contain status information, not authorization headers.
        error = result.stderr.strip()[:500] if status == 'error' else ''
        if status == 'error' and not error:
            error = 'The request returned no suggestions.'
        timed_out = 'timed out' in error.lower() or 'timeout' in error.lower()
        return {**case, 'status': status, 'suggestions': suggestions,
                'suggestion_count': len(suggestions), 'duration_ms': elapsed, 'error': error,
                'timed_out': timed_out}
    except (OSError, subprocess.TimeoutExpired) as exc:
        timed_out = isinstance(exc, subprocess.TimeoutExpired)
        return {**case, 'status': 'error', 'suggestions': [], 'suggestion_count': 0,
                'duration_ms': round((time.perf_counter() - started) * 1000, 1),
                'error': type(exc).__name__, 'timed_out': timed_out}


def is_timeout(record):
    error = str(record.get('error', '')).lower()
    return bool(record.get('timed_out')) or 'timed out' in error or 'timeout' in error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='New JSONL results file')
    parser.add_argument('--workers', type=int, default=1, choices=range(1, 9),
                        help='Concurrent requests (must be 1 when timeout cutoff is enabled)')
    parser.add_argument('--max-consecutive-timeouts', type=int, default=20,
                        help='Stop after more than this many consecutive request timeouts (default: 20)')
    parser.add_argument('--model', help='Ollama model to use instead of the configured default')
    parser.add_argument('--thinking', choices=('auto', 'on', 'off'), default='auto',
                        help='Ollama thinking mode; auto leaves the model default')
    parser.add_argument('--cold-start', action='store_true',
                        help='Unload the Ollama model between prompts and measure each cold load')
    parser.add_argument('--warm-start', action='store_true',
                        help='Send an unscored request through request.sh to load the configured model first')
    parser.add_argument('--continue-on-error', action='store_true',
                        help='Attempt remaining prompts after the first request fails')
    parser.add_argument('--sample-per-category', type=int,
                        help='Select this many prompts from each category using --seed')
    parser.add_argument('--seed', type=int, default=20261127,
                        help='Seed for reproducible stratified sampling (default: 20261127)')
    parser.add_argument('--category', action='append', help='Only run the specified category; repeat to select several')
    args = parser.parse_args()
    if args.max_consecutive_timeouts < 1:
        raise ValueError('--max-consecutive-timeouts must be positive.')
    if args.workers != 1:
        raise ValueError('--workers must be 1 to enforce the consecutive-timeout cutoff.')
    dataset, cases = load_cases()
    if args.category:
        known = {case['category'] for case in cases}
        if set(args.category) - known:
            raise ValueError('Unknown benchmark category.')
        cases = [case for case in cases if case['category'] in args.category]
    cases = sample_cases(cases, args.sample_per_category, args.seed)
    if not cases:
        raise ValueError('No benchmark prompts were selected.')
    backend, model, token = choose_backend()
    if args.model:
        if backend != 'ollama':
            raise ValueError('--model can only be used with Ollama.')
        model = args.model
    if args.thinking != 'auto' and backend != 'ollama':
        raise ValueError('--thinking can only be used with Ollama.')
    if args.cold_start and backend != 'ollama':
        raise ValueError('--cold-start can only be used with Ollama.')
    if args.warm_start and backend != 'ollama':
        raise ValueError('--warm-start can only be used with Ollama.')
    if args.cold_start and args.workers != 1:
        raise ValueError('--cold-start requires --workers 1.')
    if args.cold_start and args.warm_start:
        raise ValueError('--warm-start cannot be combined with --cold-start.')
    model_id = ollama_model_id(model) if backend == 'ollama' else None
    if args.cold_start:
        ensure_model_unloaded(model)
    provider = json.loads((ROOT / 'example.ai-providers.json').read_text(encoding='utf-8'))[backend]
    provider.update(model=model, token=token)
    if args.thinking != 'auto':
        provider['think'] = args.thinking == 'on'
    if args.cold_start:
        provider['keep_alive'] = 0
    metadata = run_metadata(backend, provider)
    output = args.output.resolve()
    summary_path = Path(str(output) + '.summary.json')
    if not output.parent.is_dir():
        raise ValueError('The output directory must already exist.')

    # Exclusive, private files prevent accidental overwrite or broad readability.
    result_fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        summary_fd = os.open(summary_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except BaseException:
        os.close(result_fd)
        output.unlink()
        raise

    start = utc_now()
    summary_base = {'schema_version': 1, 'run_status': 'running', 'started_at_utc': start,
        'backend': backend, 'requested_model': model, 'request_path': 'request.sh',
        'workers': args.workers, 'thinking_mode': args.thinking,
        'continue_on_error': args.continue_on_error,
        'max_consecutive_timeouts': args.max_consecutive_timeouts,
        'warm_start': args.warm_start,
        'cold_start': args.cold_start, 'keep_alive_seconds': 0 if args.cold_start else None,
            'model_id': model_id,
        'sample_per_category': args.sample_per_category,
        'sampling_seed': args.seed if args.sample_per_category is not None else None,
        'selected_prompt_ids': [case['id'] for case in cases],
        'request_helper_sha256': hashlib.sha256((ROOT / 'request.sh').read_bytes()).hexdigest(),
        'benchmark_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'dataset_sha256': hashlib.sha256(dataset).hexdigest(),
        'system_message_sha256': hashlib.sha256(provider['system_message'].encode()).hexdigest(),
        **metadata}
    records = []
    with os.fdopen(result_fd, 'w', encoding='utf-8') as results, \
         os.fdopen(summary_fd, 'w', encoding='utf-8') as summary_file, \
         tempfile.TemporaryDirectory(prefix='zsh-ai-benchmark-') as temp:
        warmup = None

        def write_summary(value):
            summary_file.seek(0)
            summary_file.truncate()
            json.dump(value, summary_file, indent=2, ensure_ascii=False)
            summary_file.write('\n')
            summary_file.flush()

        write_summary({**summary_base, 'expected_prompts': len(cases), 'attempted_prompts': 0,
                       'successful_prompts': 0, 'failed_prompts': 0, 'warmup': warmup})
        temp_dir = Path(temp)
        config = temp_dir / 'providers.json'
        selection = temp_dir / 'selected-provider.txt'
        config_fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(config_fd, 'w', encoding='utf-8') as config_file:
            json.dump({backend: provider}, config_file)
        selection.write_text(backend, encoding='utf-8')

        if args.warm_start:
            warmup_record = run_case(
                {'id': 'warmup-01', 'category': 'warmup',
                 'prompt': 'Return exactly one short response: READY.'},
                config, selection)
            warmup = {key: warmup_record[key]
                      for key in ('status', 'duration_ms', 'timed_out', 'error')}
            write_summary({**summary_base, 'expected_prompts': len(cases), 'attempted_prompts': 0,
                           'successful_prompts': 0, 'failed_prompts': 0, 'warmup': warmup})
            print(f"Warm-up request: {warmup['status']} ({warmup['duration_ms']} ms)", flush=True)

        timeout_streak = 0
        stop_reason = None

        def save(record):
            records.append(record)
            results.write(json.dumps(record, ensure_ascii=False) + '\n')
            results.flush()
            write_summary({**summary_base, 'expected_prompts': len(cases),
                           'attempted_prompts': len(records),
                           'successful_prompts': sum(item['status'] == 'ok' for item in records),
                           'failed_prompts': sum(item['status'] != 'ok' for item in records),
                           'timed_out_prompts': sum(is_timeout(item) for item in records),
                           'consecutive_timeout_streak': timeout_streak,
                           'warmup': warmup})
            if len(records) % 10 == 0 or record['status'] != 'ok':
                print(f"Completed {len(records)}/{len(cases)} ({sum(r['status'] == 'ok' for r in records)} successful)", flush=True)

        # Sequential requests keep prompt order deterministic and make the timeout
        # streak cutoff exact, without queued work continuing after the stop point.
        for index, case in enumerate(cases):
            if args.cold_start:
                ensure_model_unloaded(model)
            record = run_case(case, config, selection)
            timeout_streak = timeout_streak + 1 if is_timeout(record) else 0
            save(record)
            if args.cold_start:
                ensure_model_unloaded(model)
            if timeout_streak > args.max_consecutive_timeouts:
                stop_reason = (f"Exceeded {args.max_consecutive_timeouts} consecutive timeouts "
                               f"at prompt {case['id']}.")
                break
            if index == 0 and record['status'] != 'ok' and not args.continue_on_error:
                stop_reason = 'Stopped after the first request failed.'
                break

        successful = [item for item in records if item['status'] == 'ok']
        times = [item['duration_ms'] for item in successful]
        counts = {category: {'total': sum(x['category'] == category for x in records),
                            'successful': sum(x['category'] == category for x in successful),
                            'five_lines': sum(x['category'] == category and x['suggestion_count'] == 5 for x in successful)}
                  for category in sorted({case['category'] for case in cases})}
        run_status = 'stopped_timeout_streak' if timeout_streak > args.max_consecutive_timeouts else (
            'stopped_initial_failure' if stop_reason else 'completed')
        summary = {**summary_base, 'run_status': run_status, 'finished_at_utc': utc_now(),
            'expected_prompts': len(cases), 'attempted_prompts': len(records),
            'successful_prompts': len(successful), 'failed_prompts': len(records) - len(successful),
            'timed_out_prompts': sum(is_timeout(item) for item in records),
            'consecutive_timeout_streak': timeout_streak, 'stop_reason': stop_reason,
            'warmup': warmup,
            'five_line_responses': sum(x['suggestion_count'] == 5 for x in successful),
            'median_duration_ms': round(statistics.median(times), 1) if times else None,
            'categories': counts, 'semantic_correctness_evaluated': False,
            'suggestions_executed': False}
        write_summary(summary)
    print(f'Results saved to {output}\nSummary saved to {summary_path}')
    return 0 if len(records) == len(cases) and len(successful) == len(cases) else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f'Benchmark error: {exc}', file=sys.stderr)
        sys.exit(2)
