# Antigravity usage

The Overview's Antigravity card shows T3 Code's Antigravity limits: each model group's 5-hour and weekly windows (remaining percentage and reset), labelled as T3 labels them ("Gemini Models · 5-hour", "Claude and GPT models · Weekly").

## Source

Google's terms forbid using an Antigravity sign-in through third-party proxies, so the gateway holds no Antigravity login and never reads these limits. T3 Code signs its Antigravity agent in to Google directly, and the dashboard reads the limits the way T3 does: with Google's official CLI.

`scripts/collect-antigravity-usage.py` runs every ten minutes as the desktop user (`personal-codex-router-antigravity-usage.timer`, systemd `--user`):

1. It finds T3's managed CLI through `~/.t3/tools/antigravity-acp/linux-x64/active.json` and needs version 1.5.22 or newer for `usage`.
2. It copies T3's sign-in token (`~/.t3/userdata/providers/antigravity/<profile>/antigravity-acp/antigravity-oauth-token`) into a private home, `~/.local/state/personal-codex-router/antigravity-usage-home/.gemini/antigravity-cli/` (directories 0700, file 0600). T3's profile and token are never changed.
3. It runs `antigravity usage --json` there with a clean environment, closed stdin and a 30-second limit.
4. It publishes only group names, windows, used and remaining percentages, reset times, the measurement time, the CLI version and an error code to `/var/lib/personal-codex-router-watch/antigravity.json` (0640, readable by the dashboard). The token, email, project IDs and raw CLI output are never written or logged.

Without T3's sign-in token, or without a usable CLI, it makes no Google call; the card shows "Signed out in T3" or the CLI problem. A failed read keeps the last good reading, marked last known. A reading older than 25 minutes is stale. Hosts without T3's Antigravity get no card.

The card has no routing switch, account menu or router request counts: it is not a gateway account.

## Deploy

`--claude-watch-only` and full installs ship the collector and its user units and enable the timer. To read once by hand: `systemctl --user start personal-codex-router-antigravity-usage.service`.
