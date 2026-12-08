#!/usr/bin/env python3
"""Read Antigravity limits with Google's official CLI, as T3 Code does; publish only usage metadata.

The gateway never holds an Antigravity sign-in (Google's terms forbid proxying it).
This runs as the desktop user, copies T3's token into a private home for the CLI,
and never writes or logs the token, the email, project IDs or raw CLI output.
"""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

T3 = Path.home() / '.t3'
TOOLS = T3 / 'tools/antigravity-acp/linux-x64'
PROFILES = T3 / 'userdata/providers/antigravity'
USAGE_HOME = Path.home() / '.local/state/personal-codex-router/antigravity-usage-home'
SNAPSHOT = Path('/var/lib/personal-codex-router-watch/antigravity.json')
MIN_VERSION = (1, 5, 22)  # First CLI with `usage`.
WINDOWS = {'5h': 'five_hour', 'weekly': 'seven_day'}
GROUP = re.compile(r'[A-Za-z0-9][A-Za-z0-9 .,&()+/-]{0,63}')


def stamp(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()


def epoch(value):
    """Seconds since the epoch; an unused bucket's 1970 reset means none."""
    if type(value) not in (int, float):
        try:
            # Go timestamps carry nanoseconds; Python parses at most microseconds.
            parsed = dt.datetime.fromisoformat(re.sub(r'(\.\d{6})\d+', r'\1', value.replace('Z', '+00:00')))
            value = parsed.timestamp() if parsed.tzinfo else None
        except (AttributeError, ValueError, TypeError, OverflowError):
            return None
    return value if value is not None and math.isfinite(value) and value > 0 else None


def parse_usage(payload):
    """Allowlist `usage --json` output: group name, window, used %, reset."""
    data = payload.get('command') if isinstance(payload, dict) else None
    data = data.get('data') if isinstance(data, dict) else None
    groups = data.get('groups') if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise ValueError('parse')
    windows = []
    for group in groups:
        group = group if isinstance(group, dict) else {}
        name = group.get('name') if isinstance(group.get('name'), str) and GROUP.fullmatch(group['name']) else None
        for bucket in group.get('buckets') if name and isinstance(group.get('buckets'), list) else []:
            bucket = bucket if isinstance(bucket, dict) else {}
            fraction, reset = bucket.get('remaining_fraction'), epoch(bucket.get('reset_time'))
            if fraction is None and reset is not None:
                fraction = 0  # Protobuf JSON omits a zero fraction; a reported reset marks it exhausted.
            if (bucket.get('window') not in WINDOWS or type(fraction) not in (int, float)
                    or not 0 <= fraction <= 1 or any(w['group'] == name and w['window'] == bucket['window'] for w in windows)):
                continue
            used = round((1 - fraction) * 100, 2)
            windows.append({'group': name, 'window': bucket['window'], 'used': used,
                            'remaining': round(100 - used, 2), 'resets_at': reset})
    if not windows:
        raise ValueError('no_usage_data')
    # Each group's 5-hour window leads its weekly one, as in T3; groups keep the CLI's order.
    order = list(dict.fromkeys(w['group'] for w in windows))
    return sorted(windows, key=lambda w: (order.index(w['group']), list(WINDOWS).index(w['window'])))


def previous_windows(path):
    try:
        raw = json.loads(path.read_text())
        return parse_usage({'command': {'data': {'groups': [
            {'name': w['group'], 'buckets': [{'window': w['window'], 'remaining_fraction': w['remaining'] / 100,
                                              'reset_time': w['resets_at']}]}
            for w in raw['windows']]}}}), raw
    except (OSError, ValueError, UnicodeError, TypeError, KeyError, AttributeError):
        return [], {}


def cli():
    """T3's managed CLI from active.json, or an error code."""
    try:
        release = json.loads((TOOLS / 'active.json').read_text())['releaseId']
        folder = TOOLS / 'versions' / release
        if not re.fullmatch(r'[0-9a-f]{16,128}', release) or not (folder / 'antigravity').is_file():
            raise ValueError
        version = json.loads((folder / '.install-complete.json').read_text())['version']
        parts = tuple(int(part) for part in re.fullmatch(r'(\d{1,4})\.(\d{1,4})\.(\d{1,6})', version).groups())
    except (OSError, ValueError, UnicodeError, TypeError, KeyError, AttributeError):
        return None, None, 'cli_missing'
    return folder / 'antigravity', version, None if parts >= MIN_VERSION else 'cli_outdated'


def token_file():
    tokens = [p for p in PROFILES.glob('*/antigravity-acp/antigravity-oauth-token') if p.is_file()]
    return max(tokens, key=lambda p: p.stat().st_mtime) if tokens else None


def run_usage(binary, token):
    """Mirror T3: private HOME with a copy of its token, clean environment, no stdin, 30 s."""
    target = USAGE_HOME / '.gemini/antigravity-cli'
    for folder in (USAGE_HOME.parent, USAGE_HOME, USAGE_HOME / '.gemini', target):
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
    fd, name = tempfile.mkstemp(dir=target)
    with os.fdopen(fd, 'wb') as copy, token.open('rb') as source:
        shutil.copyfileobj(source, copy)
    os.replace(name, target / 'antigravity-oauth-token')
    env = {'PATH': os.environ.get('PATH') or '/usr/local/bin:/usr/bin:/bin', 'HOME': str(USAGE_HOME),
           'AGY_ACP_FORCE_FILE_STORAGE': '1', 'AGY_CLI_DISABLE_AUTO_UPDATE': 'true',
           'SSH_CONNECTION': os.environ.get('SSH_CONNECTION') or '127.0.0.1 0 127.0.0.1 0'}
    try:
        result = subprocess.run([str(binary), 'usage', '--json'], cwd=USAGE_HOME, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired:
        raise ValueError('cli_timeout') from None
    if result.returncode != 0 or len(result.stdout) > 1024 * 1024:
        raise ValueError('cli_error')
    try:
        return json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ValueError('parse') from None


def publish(path, data):
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            os.fchmod(output.fileno(), 0o640)
            json.dump(data, output, allow_nan=False)
            output.write('\n')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def collect(snapshot=SNAPSHOT, now=None, run=run_usage):
    if not PROFILES.is_dir():
        return None  # No Antigravity in T3 here: no card.
    now = time.time() if now is None else now
    windows, raw = previous_windows(snapshot)
    measured = raw.get('measured_at') if epoch(raw.get('measured_at')) else None
    binary, version, error = cli()
    token = token_file()
    if token is None:
        windows, measured, error = [], None, 'not_signed_in'  # No Google call without T3's sign-in.
    elif error is None:
        try:
            windows, measured = parse_usage(run(binary, token)), stamp(now)
        except (OSError, ValueError) as exc:
            error = str(exc) if str(exc) in ('cli_timeout', 'cli_error', 'parse', 'no_usage_data') else 'cli_error'
    data = {'status': 'ok' if error is None else 'error', 'error': error, 'measured_at': measured,
            'attempted_at': stamp(now), 'cli_version': version, 'windows': windows}
    publish(snapshot, data)
    return data


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=SNAPSHOT)
    try:
        collect(parser.parse_args().output)
    except Exception:
        print('Antigravity usage snapshot could not be published')
        raise SystemExit(1)
