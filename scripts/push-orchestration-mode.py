#!/usr/bin/env python3
"""Push only the desktop hook's mode and the original gateway observation time."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

OVERVIEW = 'http://127.0.0.1:8320/api/overview?usage=0'
WRITE_MODE = """
set -eu
cd "$HOME/.local/state/router-orchestration"
tmp=$(mktemp .mode.XXXXXX)
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
chmod 400 "$tmp"
mv -fT "$tmp" mode.json
"""
MODES = ('Codex + Claude', 'Claude only', 'Codex only', 'Codex + Claude · Astra-led',
         'Codex + Claude · Conservation', 'Codex + Claude · Reserve')


def snapshot(hook, data):
    now = datetime.now(timezone.utc)
    gateway = data['gateway']
    checked = hook.timestamp(gateway['checked_at'])
    generated = hook.timestamp(data['generated_at'])
    if (not checked or not generated or not checked <= generated <= now
            or (now - checked).total_seconds() > 180 or gateway.get('online') is not True):
        return {}
    for name in ('accounts', 'claude_accounts'):
        rows = gateway.get(name)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return {}
    # Older desktop hooks have only classify_mode.
    mode = getattr(hook, 'routing_mode', hook.classify_mode)(data, now)
    if mode not in MODES:
        return {}
    return {'mode': mode, 'checked_at': checked.isoformat()}


def main(host):
    import orchestration_mode
    try:
        # Use the hook's transport-only fallback once, still on loopback.
        data = orchestration_mode.fetch_dashboard((OVERVIEW, OVERVIEW))
    except Exception:
        # A slow dashboard says nothing about the mode; the worker expires its last reading itself.
        sys.exit('Dashboard not readable. Remote status left to expire.')
    try:
        status = snapshot(orchestration_mode, data)
    except Exception:
        # Invalidate a previous success immediately, without logging dashboard details.
        status = {}
    subprocess.run(['/usr/bin/ssh', '-aTx', '-o', 'BatchMode=yes', '-o', 'IdentityAgent=none',
                    '-o', 'StrictHostKeyChecking=yes', '-o', 'ClearAllForwardings=yes',
                    '-o', 'ConnectTimeout=5', '--', host, WRITE_MODE],
                   input=json.dumps(status).encode(), check=True, timeout=12)
    if not status:
        sys.exit('No current orchestration mode. Remote status cleared.')


if __name__ == '__main__':
    sys.path.insert(0, str(Path.home() / '.claude/hooks'))
    main(sys.argv[1])
