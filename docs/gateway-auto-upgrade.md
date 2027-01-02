# Automatic gateway upgrades

`scripts/upgrade-gateway.py` (deployed to `/opt/personal-codex-router/`) upgrades
CLIProxyAPI the way the [8.1.12 runbook](gateway-upgrade-8.1.12-2026-12-02.md) did by hand:
it installs the new release next to the current one, switches, smoke-tests it and rolls
back on its own if anything fails.

## What runs when

`personal-codex-router-gateway-upgrade.timer` fires daily at 09:00 local time, during the day so
someone is around if an upgrade misbehaves. It is not `Persistent`: a run missed while the
desktop was off waits for the next 09:00 rather than switching at boot, possibly at night. The root oneshot
`personal-codex-router-gateway-upgrade.service`:

1. Starts `personal-codex-router-release-check.service` first, which refreshes the
   dashboard's "Gateway X is available" notice. That check has no timer of its own any more,
   so the two can't race. If GitHub's anonymous rate limit is used up, it waits for the
   reset, so the upgrade can start up to about an hour late.
2. Reads the current version from the active `zz-gateway-<version>.conf` drop-in, falling
   back to the base unit's `ExecStart` on fresh installs, and checks the live process's binary.
3. Picks the newest stable GitHub release that is newer than that, at least 12 hours old
   (`--min-age-hours`; 24 hours left releases up to two days behind with one 09:00 run), and not
   rejected by an earlier rollback.
4. Downloads it into a fresh private scratch directory. The archive must match
   `checksums.txt`, and both files must match GitHub's asset digests. It then installs
   `/opt/cliproxyapi/<version>/cli-proxy-api` (root, 0755), checks that `-h` reports the
   version, and stages `zz-gateway-<version>.conf.staged`. systemd ignores a staged file.
5. Runs the pre-check. Any of the following stops the upgrade and posts "needs a manual upgrade":
   - a major-version change;
   - a `config-version` the new binary does not accept (read from its error string);
   - a live config key that the running binary recognises but the new one does not
     (matched by struct tag or by v8 path in each binary);
   - a change in the native plugin ABI (`sdk/pluginabi/types.go` at both tags; the fast-mode
     plugin needs ABI 1). An unreadable ABI is logged and retried next run without a notice.
6. Validates the staged binary for the dashboard (see [Dashboard validation](#dashboard-validation)).
   A failed check never stops the upgrade; it only leaves that feature off.
7. Does not wait for idle. The gateway is never idle long enough (an earlier 120-second
   idle wait left 8.1.25 and 8.1.27 staged for nights), so the restart cuts any request in
   flight and clients retry. New connections wait until the accounts have loaded: a temporary
   nftables table (`pcr_gateway_hold`) drops their first packets, because the gateway answers
   `400 unknown provider` for a moment after starting and Claude Code does not retry that. The
   kernel lifts the hold after 60 seconds even if the upgrader dies; without `nft` the restart goes ahead unheld.
8. Runs the same tiny Codex and Claude inference probes used after the switch. If either
   fails, it logs the baseline failure and leaves the release staged without rejecting it.
   Otherwise, it runs the regular `personal-codex-router-backup.service` unless that backup
   last succeeded within eight hours, as the nightly one normally has. It then copies config,
   auth and drop-ins (with `sha256.json` and the effective unit) to
   `/var/lib/cliproxyapi-upgrade-backups/auto-cutover-<version>-<UTC>/`. It keeps the
   last three of these. If `config.yaml` changed during the backup, it stops and retries the
   next day.
9. Switches. It drains the usage queue, renames `zz-gateway-<old>.conf` to
   `zz-gateway-<old>.conf.rollback-<new>` and the staged file to `zz-gateway-<new>.conf`,
   then runs `daemon-reload` and restarts `cliproxyapi`. When the base unit selected the old
   version, only the staged file is renamed; the base unit stays available for rollback.
10. Smoke-tests the new process:
   - Management answers within 60 s.
   - The binary and `X-CPA-VERSION` match the new version.
   - The `config.yaml` SHA-256, owner and mode are unchanged.
   - `server.server-id` is in use and local KV stays disabled.
   - The effective unit's `ReadWritePaths` grants write access to `config.yaml`.
   - The effective v8 config matches the file for retry 5/45, transient cooldown 15, Claude
     model-level cooling and the Claude `request-scoped-errors` rules.
   - `/v1/models` still lists every Codex and Claude model it listed before (including
     gpt-6.3-astra today).
   - One tiny real request succeeds on `gpt-6.2-astra` and one on `claude-haiku-5-5`
     (each is tried twice).
   - The new PID refreshes the fast-mode plugin status file.
   - The overlay catalog refresh reports both overlay paths.
   - The dashboard's `/api/health` reports a healthy gateway.
11. On success, it prunes old versions and posts one "Gateway upgraded" notice. If a
   dashboard feature is still off for the new version, the notice names it and the failed check.

Results go to `/var/lib/personal-codex-router/gateway-upgrade.json`. The dashboard turns
each event into an inbox notice (`kind: gateway_upgrade`) for a week, and `router-ops.py`
delivers it to the desktop once. Rollbacks are critical, everything else is normal.
A refusal or a download failure is posted once per version pair.

## Dashboard validation

Dashboard Codex sign-in and conversation moves only run on gateway versions proven safe for them.
The hardcoded lists (`TESTED_GATEWAYS` in `dashboard/signin.py`, `MOVE_TESTED_GATEWAYS` in
`dashboard/server.py`) cover releases up to 8.1.23. Newer ones are validated automatically:

- **Sign-in:** `tests/gateway_replace_integration.py --assume-tested` (50 randomized replacements,
  12 in-flight refresh races, the next-refresh, idle Pro→Free and restart checks).
- **Moves:** `tests/gateway_upgrade_isolated.py --moves-only`: pin a Codex and a Claude session, change
  the TTL in place, release each account's pins, and require `cache miss, new binding` on the next request.

Both run against the exact binary on loopback with synthetic credentials and mock upstreams, never
the live gateway, its config or its accounts. They are installed under
`/opt/personal-codex-router/tests/` and run in a transient `systemd-run` unit as a throwaway
`DynamicUser` with a private `/tmp`, so they never run as root or from a checkout. Each takes about
a minute and is stopped after 5 minutes. The sign-in harness uses fixed ports 18417/18419; the move
harness picks free ports.

Each pass is added to `/var/lib/personal-codex-router/validated-gateways.json`
(`{"signin": [...], "moves": [...]}`, root 0644). The dashboard accepts a version that is in its
hardcoded list or in this file for that feature; a missing or unreadable file means the hardcoded
lists only.
The journal and notices show only check names, exit codes and exception types, never harness output.

A run that finds no newer release validates the running version if a feature is still off for it,
so a failed or interrupted check is retried at the next 09:00. To validate the running version now,
without switching or restarting (it takes the upgrade lock):

```sh
sudo -n /usr/bin/python3 /opt/personal-codex-router/upgrade-gateway.py --validate
```

## What it changes on its own

- New `/opt/cliproxyapi/<version>/` directories and `zz-gateway-*` drop-ins.
- One gateway restart per upgrade, plus one more if it rolls back.
- Backups, its state file and `validated-gateways.json`.
- Pruning after a successful upgrade. It keeps the current version, the two older
  non-rejected versions below it, its rollback target, the base unit's version and any newer
  non-rejected staged ones. Rejected releases and their staged selectors are deleted.
  It deletes the other version
  directories, and the pure `ExecStart` selector drop-ins that point at them (parked
  `.rollback-*` and `.staged` files, and the old `model-catalog-updates.conf`
  override). A drop-in that does anything else keeps every version it names.

It restores `config.yaml` from this run's backup if startup changed its hash, keeping the
watched inode, owner and mode. It never edits auth files, accounts, routing or the dashboard,
upgrades across a major version, or installs a draft or prerelease.

## Rollback

If the switch or smoke test raises an exception, including SIGTERM, the upgrader renames
`zz-gateway-<new>.conf` back to `.staged` and the parked file back to
`zz-gateway-<old>.conf` (or lets the base unit apply again). It restores changed config bytes
from this run's backup before restarting. It then reloads, restarts, and runs
the same smoke test against the old version. The new version is added to `rejected` in
the state file, so it is never retried; a later release is. If the rollback's own smoke
test fails too, it posts a critical "check the gateway now" notice. An inference probe that
failed in the baseline is skipped during rollback. The unit allows one hour to complete
and twenty minutes for rollback after a stop; further SIGTERM signals are ignored while
rolling back. Its shared `/tmp` keeps the desktop daemon's socket symlink visible.

Manual rollback to the previous version, now:

```sh
sudo -n systemd-run --unit=pcr-gateway-rollback --wait --pipe --property=PrivateTmp=no --property=TimeoutStopSec=30min \
  /usr/bin/python3 /opt/personal-codex-router/upgrade-gateway.py --rollback
```

This also rejects the version you leave. It refuses to go below 8.1.0, because 8.0.x
rejects the `server.server-id` key; for that, follow the 8.1.12 runbook's rollback.

## Other commands

- `upgrade-gateway.py --dry-run [--version X --min-age-hours 0]`: downloads and verifies
  into scratch, runs the pre-check, and prints the switch and prune plan. It changes nothing.
- `--stage-only`: installs and stages, then stops before switching.
- `--version X`: upgrades only to that exact stable version.
- Watch a run: `journalctl -fu personal-codex-router-gateway-upgrade.service`. One-off runs
  started with `systemd-run --unit=<name> --no-block …` log under `<name>.service`; stop one
  before it switches with `sudo -n systemctl stop <name>.service`.
- `--validate`: validates the running version for dashboard sign-in and moves; see above.

## First run: 8.1.12 → 8.1.21 (2026-12-11)

- [v8.1.21](https://github.com/router-for-me/CLIProxyAPI/releases/tag/v8.1.21) was published
  2026-12-11 15:11 UTC. Its archive SHA-256 `a232aaf57e6cd591c66227c0b18c40e49eaba6dd65a9a50861a651cbec35f3b3`
  matches `checksums.txt` and GitHub's digest. The installed binary
  `/opt/cliproxyapi/8.1.21/cli-proxy-api` has SHA-256
  `527fac38667a14e684993afdd8fcf8c464fbadf1eeb7e4f451d845e1f7520222`.
- The pre-check passed: config-version 8, no live key dropped, and plugin ABI 1 on both
  versions. 8.1.13–8.1.21 add no config migration. The changes relevant here are Claude
  header, TLS and cloak fixes (cloaking is off here), Codex quota 429 classification and
  auth reconciliation fixes. The rest is Meta, Google, Antigravity and plugin work.
- Isolated gates on 8.1.21, run on scratch with synthetic credentials:
  - Sign-in replacement (`gateway_replace_integration.py --assume-tested`): 50/50 randomized,
    12/12 in-flight refresh races, plus the next-refresh, idle Pro→Free and restart checks.
  - Routing (`gateway_upgrade_isolated.py`): 76/76 with the candidate fixtures, including
    the Claude native wire profile, the 404/502/529 request-error rules and the TTL-change
    pin release for both providers (the move gate).
  - 8.1.21 is therefore added to `TESTED_GATEWAYS` and `MOVE_TESTED_GATEWAYS`.
  - The fast-mode and Codex WebSocket isolated harnesses were not rerun. Their version
    assertions still name 8.1.12. The live smoke test covers plugin loading.
- The automatic upgrader switched to 8.1.21 on 2026-12-11 at 20:37 -03. The smoke test
  passed. The daily timer is enabled and confirmed 8.1.21 was current on 2026-12-12.

## Astra 6.3 Persistent on 8.1.23 (2026-12-12)

[Codex 0.177.3](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/protocol/src/openai_models/reasoning_effort.rs#L36-L37)
encodes Persistent as `reasoning.effort = "disabled"` on the Responses API.
[CLIProxyAPI 8.1.23](https://github.com/router-for-me/CLIProxyAPI/blob/v8.1.23/internal/thinking/validate.go#L89-L93)
accepts that value for a Codex model advertising the Persistent mode. Leave the model catalog
and default effort unchanged. The client selects Persistent explicitly.

The SHA-256 of the official Linux amd64 archive,
`29bf9f8e78220c627e3bb04e7a9cded00daa0286e7cbdd6fb590abbd1d01ebb2`,
matches `checksums.txt` and GitHub’s asset digest. The extracted `cli-proxy-api` binary has SHA-256
`72e45fbe237c37727c0e73936dd9610957b756c7ef34339016f6f4afd61f031f`.

With synthetic accounts, `gateway_replace_integration.py --assume-tested` passed all 50
randomized replacements and 12 refresh races. `gateway_upgrade_isolated.py` passed 80 checks,
including TTL pin release for both providers and a mock upstream receiving the original
`disabled` and `high` values. These checks qualify 8.1.23 for sign-in and moves only.

On the contributor's test host, the upgrader pre-check passed, including the plugin ABI check,
and the live smoke test confirmed that the fast-mode plugin loaded. Both gates and the archive
and binary hashes were rerun here on 2026-12-12 with the same results; the upgrader switched this
deployment to 8.1.23 on 2026-12-12 at 12:15 -03 through a one-off `--version 8.1.23 --min-age-hours 0` run;
the smoke test passed and the nightly run confirmed it current on 2026-12-13. The separate
fast-mode and Codex WebSocket harnesses were not rerun for 8.1.23.

## 8.2 removes the v0 management API (2027-01-02)

[8.2.0](https://github.com/router-for-me/CLIProxyAPI/pull/9463) returns 404 for the built-in
`/v0/management` routes the dashboard, collector and upgrader used, so its switch failed the smoke
test (`management did not answer within 60 s`) and rolled back to 8.1.44 on its own. Everything now
uses `/v8/management`, which 8.1 also serves. 8.2.0 stays rejected; the next release is tried as
usual. 8.1.44 and 8.2.1 both pass the sign-in and move gates with synthetic accounts.
