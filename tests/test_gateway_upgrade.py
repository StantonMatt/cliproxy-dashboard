"""Pure decisions of the automatic gateway upgrader."""
import datetime as dt
from contextlib import ExitStack, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('upgrade_gateway', ROOT / 'scripts/upgrade-gateway.py')
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)

ARGS = ' -config /etc/cliproxyapi/config.yaml'


def selector(version, comment='# note\n'):
    return f'[Service]\n{comment}ExecStart=\nExecStart=/opt/cliproxyapi/{version}/cli-proxy-api{ARGS}\n'


LIVE = {'model-catalog-updates.conf': selector('7.3.11', ''),
        'zz-config-write.conf': '[Service]\nReadWritePaths=/etc/cliproxyapi/config.yaml\n',
        'zz-gateway-8.0.43.conf.staged': selector('8.0.43'),
        'zz-gateway-8.0.47.conf.rollback-8.0.79': selector('8.0.47'),
        'zz-gateway-8.0.79.conf.rollback-8.1.12': selector('8.0.79'),
        'zz-gateway-8.1.12.conf': selector('8.1.12')}


def release(tag, hours_old, draft=False, prerelease=False, now=1_800_000_000):
    published = dt.datetime.fromtimestamp(now - hours_old * 3600, dt.timezone.utc).isoformat().replace('+00:00', 'Z')
    return dict(tag_name=tag, draft=draft, prerelease=prerelease, published_at=published)


class UpgradeDecisionTests(unittest.TestCase):
    def test_version_keys(self):
        for value, expected in (('8.1.21', (8, 1, 21)), ('v8.1.9', (8, 1, 9)), ('8.1.21-rc1', None),
                                ('dev', None), (None, None)):
            with self.subTest(value):
                self.assertEqual(upgrade.vkey(value), expected)
        self.assertLess(upgrade.vkey('8.1.9'), upgrade.vkey('8.1.10'))

    def test_choose_release(self):
        now = 1_800_000_000
        rows = [release('v8.2.0', 2, draft=True), release('v8.1.22', 2, prerelease=True), release('v8.1.21', 6),
                release('v8.1.20', 40), release('v8.1.19', 60), release('v8.1.12', 200), release('nightly', 1)]
        for case, kwargs, expected in (
                ('newest old enough', dict(min_age=24 * 3600), '8.1.20'),
                ('no soak', dict(min_age=0), '8.1.21'),
                ('rejected skipped', dict(min_age=0, rejected=['8.1.21']), '8.1.20'),
                ('pinned', dict(min_age=0, pinned='8.1.19'), '8.1.19'),
                ('pinned but too young', dict(min_age=24 * 3600, pinned='8.1.21'), None),
                ('nothing newer', dict(min_age=0, current='8.1.21'), None)):
            with self.subTest(case):
                current = kwargs.pop('current', '8.1.12')
                self.assertEqual(upgrade.choose_release(rows, current, now, **kwargs)[0], expected)

    def test_selector_parsing(self):
        for text, expected in ((selector('8.1.12'), ('8.1.12', ARGS)),
                               (selector('8.1.12', '; other\n'), ('8.1.12', ARGS)),
                               (LIVE['zz-config-write.conf'], None),
                               (selector('8.1.12') + 'Environment=X=1\n', None),
                               ('[Service]\nExecStart=/opt/cliproxyapi/8.1.12/cli-proxy-api\n', None)):
            with self.subTest(text):
                self.assertEqual(upgrade.selector(text), expected)
        self.assertEqual(upgrade.active_selector(LIVE), 'zz-gateway-8.1.12.conf')
        self.assertEqual(upgrade.current_version(LIVE), '8.1.12')
        self.assertEqual(upgrade.selector(upgrade.staged_text('8.1.21', ARGS, '2026-12-11')), ('8.1.21', ARGS))

    def test_switch_and_rollback_round_trip(self):
        staged = LIVE | {'zz-gateway-8.1.21.conf.staged': selector('8.1.21')}
        plan = upgrade.switch_plan(staged, '8.1.12', '8.1.21')
        switched = upgrade.apply_plan(staged, plan)
        self.assertEqual(upgrade.current_version(switched), '8.1.21')
        self.assertIn('zz-gateway-8.1.12.conf.rollback-8.1.21', switched)
        previous, back = upgrade.rollback_plan(switched, '8.1.21')
        restored = upgrade.apply_plan(switched, back)
        self.assertEqual(previous, '8.1.12')
        self.assertEqual(set(restored), set(staged))
        self.assertEqual(upgrade.current_version(restored), '8.1.12')
        for case, dropins, current in (('not staged', LIVE, '8.1.12'),
                                       ('wrong current', staged, '8.0.79'),
                                       ('already parked', staged | {'zz-gateway-8.1.12.conf.rollback-8.1.21': ''}, '8.1.12')):
            with self.subTest(case), self.assertRaises(upgrade.StepError):
                upgrade.switch_plan(dropins, current, '8.1.21')
        with self.assertRaises(upgrade.StepError):
            upgrade.rollback_plan(LIVE | {'zz-gateway-8.0.30.conf.rollback-8.1.12': selector('8.0.30')}, '8.1.12')

    def test_failed_rename_undoes_the_completed_ones(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade, 'DROPINS', Path(directory)):
            for name in ('zz-gateway-8.1.12.conf', 'zz-gateway-8.1.21.conf.staged', 'zz-gateway-8.1.21.conf'):
                (Path(directory) / name).write_text(name)
            with self.assertRaises(upgrade.StepError):
                upgrade.rename_dropins([('zz-gateway-8.1.12.conf', 'zz-gateway-8.1.12.conf.rollback-8.1.21'),
                                        ('zz-gateway-8.1.21.conf.staged', 'zz-gateway-8.1.21.conf')])
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()),
                             ['zz-gateway-8.1.12.conf', 'zz-gateway-8.1.21.conf', 'zz-gateway-8.1.21.conf.staged'])

    def test_base_unit_switch_and_rollback(self):
        with patch.object(upgrade, 'systemctl_show', return_value=str(ROOT / 'config/cliproxyapi.example.service')):
            base = upgrade.base_selector()
        current, candidate = '8.1.23', '8.1.24'
        self.assertEqual(base, (current, ARGS))
        for case, initial in (('no drop-in directory', {}), ('non-selector drop-in', {'zz-config-write.conf': LIVE['zz-config-write.conf']})):
            with self.subTest(case), tempfile.TemporaryDirectory() as directory, \
                    patch.object(upgrade, 'DROPINS', Path(directory) / 'dropins'):
                self.assertEqual(upgrade.read_dropins(), {})
                if initial:
                    upgrade.DROPINS.mkdir()
                    for name, text in initial.items():
                        (upgrade.DROPINS / name).write_text(text)
                self.assertEqual(upgrade.current_version(upgrade.read_dropins(), base), current)
                upgrade.stage_dropin(current, candidate, base)
                staged = upgrade.read_dropins()
                upgrade.rename_dropins(upgrade.switch_plan(staged, current, candidate, base))
                self.assertEqual(upgrade.current_version(upgrade.read_dropins(), base), candidate)
                previous, plan = upgrade.rollback_plan(upgrade.read_dropins(), candidate, base)
                self.assertEqual(previous, current)
                self.assertEqual(upgrade.prune_plan([current, candidate], upgrade.read_dropins(), candidate, keep=1, base=base), ([], []))
                upgrade.rename_dropins(plan)
                self.assertEqual(upgrade.read_dropins(), staged)

    def test_prune_keeps_rollback_target_after_rejected_releases(self):
        for rejected in (['8.1.21'], ['8.1.21', '8.1.22']):
            with self.subTest(rejected=rejected):
                dropins = {'zz-gateway-8.1.12.conf.rollback-8.1.23': selector('8.1.12'),
                           'zz-gateway-8.1.23.conf': selector('8.1.23')}
                dropins.update({f'zz-gateway-{v}.conf.staged': selector(v) for v in rejected})
                installed = ['8.1.10', '8.1.11', '8.1.12', *rejected, '8.1.23', '8.1.24']
                versions, files = upgrade.prune_plan(installed, dropins, '8.1.23', rejected=rejected)
                self.assertEqual(versions, ['8.1.10', *rejected])
                self.assertEqual(files, [f'zz-gateway-{v}.conf.staged' for v in rejected])
                retained = {k: v for k, v in dropins.items() if k not in files}
                self.assertEqual(upgrade.rollback_plan(retained, '8.1.23')[0], '8.1.12')
        # Even two more recent, non-rejected directories cannot evict the rollback target.
        self.assertNotIn('8.1.12', upgrade.prune_plan(installed, dropins, '8.1.23')[0])

    def test_regular_backup_is_skipped_only_after_a_recent_success(self):
        now = upgrade.dt.datetime.now(upgrade.dt.timezone.utc)
        def status(hours, ok=True):
            return json.dumps({'ok': ok, 'last_success_at': (now - upgrade.dt.timedelta(hours=hours)).isoformat()})
        for text, recent in ((status(5), True), (status(9), False), (status(5, ok=False), False),
                             (status(-1), False), ('{}', False), ('broken', False), (None, False)):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name in ('config', 'auth', 'dropins'):
                    (root / name).mkdir()
                if text is not None:
                    (root / 'backup.json').write_text(text)
                run = Mock(return_value=SimpleNamespace(returncode=0, stdout=''))
                with patch.multiple(upgrade, BACKUP_STATUS=root / 'backup.json', BACKUPS=root / 'copies',
                                    CONFIG=root / 'config/config.yaml', AUTH=root / 'auth',
                                    DROPINS=root / 'dropins', run=run), redirect_stdout(io.StringIO()):
                    upgrade.backup('8.1.21')
                commands = [c.args for c in run.call_args_list]
                self.assertEqual(('systemctl', 'start', 'personal-codex-router-backup.service') not in commands, recent)
                # The private copy of config, auth and drop-ins is always taken.
                self.assertEqual(sum(c[0] == 'cp' for c in commands), 3)

    def test_rollback_restores_rewritten_config_on_same_inode_before_restart(self):
        original = b'config-version: 8\n'
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                config = root / 'config.yaml'
                config.write_bytes(original + (b'startup-added: true\n' if changed else b''))
                config.chmod(0o660)
                saved = root / 'backup'
                (saved / 'config').mkdir(parents=True)
                source = saved / 'config/config.yaml'
                source.write_bytes(original)
                source.chmod(0o660)
                info = config.stat()
                before = {'config_sha256': hashlib.sha256(original).hexdigest(), 'models': {'gpt-6.2-astra'}}
                dropins = {'zz-gateway-8.1.21.conf': selector('8.1.21'),
                           'zz-gateway-8.1.12.conf.rollback-8.1.21': selector('8.1.12')}
                restart = Mock(side_effect=lambda expected: self.assertEqual(config.read_bytes(), original))
                for context in (patch.object(upgrade, 'CONFIG', config), patch.object(upgrade, 'read_dropins', return_value=dropins),
                                patch.object(upgrade, 'rename_dropins'), patch.object(upgrade, 'restart', restart),
                                patch.object(upgrade, 'smoke'), patch.object(upgrade, 'notify')):
                    stack.enter_context(context)
                self.assertTrue(upgrade.roll_back('8.1.21', before, Mock(), {}, 'config changed', saved=saved))
                restored = config.stat()
                self.assertEqual((restored.st_ino, restored.st_uid, restored.st_gid, restored.st_mode),
                                 (info.st_ino, info.st_uid, info.st_gid, info.st_mode))
                if not changed:
                    self.assertEqual(restored.st_mtime_ns, info.st_mtime_ns)
                restart.assert_called_once_with({'gpt-6.2-astra'})

    def test_restart_holds_clients_until_models_load_and_always_releases(self):
        for failing, expected in ((None, {'a'}), (None, set()), ('nft', {'a'}), ('systemctl', {'a'})):
            with self.subTest(failing=failing, expected=expected):
                steps = []

                def run(*command, **kwargs):
                    steps.append(command[:2] if command[0] == 'systemctl' else command[1].split()[0])
                    if command[0] == failing and steps[-1] in ('table', 'delete', ('systemctl', 'restart')):
                        raise subprocess.CalledProcessError(1, command)

                models = Mock(side_effect=lambda: steps.append('models') or ({'a'} if steps.count('models') > 1 else set()))
                with patch.object(upgrade, 'run', run), patch.object(upgrade, 'models', models), \
                        patch.object(upgrade.time, 'sleep'):
                    if failing == 'systemctl':
                        with self.assertRaises(subprocess.CalledProcessError):
                            upgrade.restart(expected)
                    else:
                        upgrade.restart(expected)
                loaded = [] if failing == 'systemctl' else ['models', 'models']
                self.assertEqual(steps[2:], ['table', ('systemctl', 'restart'), *loaded, 'delete'])

    def test_baseline_records_inference_availability(self):
        for failing in (None, 'codex', 'claude'):
            with self.subTest(failing=failing), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / 'config.yaml'
                config.write_bytes(b'baseline')
                def probe(provider):
                    if provider == failing:
                        raise upgrade.StepError('upstream quota unavailable')
                with patch.object(upgrade, 'CONFIG', config), patch.object(upgrade, 'models', return_value={'model'}), \
                        patch.object(upgrade, 'inference', side_effect=probe) as inference:
                    before = upgrade.baseline()
                self.assertEqual(before['inference'], {p: p != failing for p in upgrade.SMOKE_MODELS})
                self.assertEqual([c.args[0] for c in inference.call_args_list], ['codex', 'claude'])

    def test_smoke_skips_inference_that_failed_baseline(self):
        data = b'unchanged'
        config = Mock()
        config.__str__ = Mock(return_value='/etc/cliproxyapi/config.yaml')
        config.read_bytes.return_value = data
        config.stat.return_value = SimpleNamespace(st_mode=0o660, st_uid=0, st_gid=1234)
        document = {'server': {'server-id': 'server', 'kv-store': {'disabled': True}}}
        for failing, writable in ((None, True), ('codex', True), ('claude', True), (None, False)):
            with self.subTest(failing=failing, writable=writable), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                before = {'config_sha256': hashlib.sha256(data).hexdigest(), 'models': set(),
                          'inference': {p: p != failing for p in upgrade.SMOKE_MODELS}}
                for name, value in dict(CONFIG=config, AUTH=Path(directory), main_pid=Mock(return_value=123),
                        running_version=Mock(return_value='8.1.12'), wait_for=Mock(), load_yaml=Mock(return_value=document),
                        call=Mock(return_value=({'X-CPA-VERSION': '8.1.12', 'X-CPA-SERVER-ID': 'server'}, document)),
                        systemctl_show=Mock(return_value=str(config) if writable else ''),
                        inference=Mock()).items():
                    stack.enter_context(patch.object(upgrade, name, value))
                stack.enter_context(patch.object(upgrade.pwd, 'getpwnam', return_value=SimpleNamespace(pw_gid=1234)))
                if not writable:
                    with self.assertRaisesRegex(upgrade.StepError, 'not writable'):
                        upgrade.smoke('8.1.12', before, Mock())
                    upgrade.inference.assert_not_called()
                    continue
                upgrade.smoke('8.1.12', before, Mock())
                upgrade.systemctl_show.assert_called_once_with('ReadWritePaths')
                self.assertEqual([c.args[0] for c in upgrade.inference.call_args_list],
                                 [p for p in upgrade.SMOKE_MODELS if p != failing])

    def test_sigterm_escapes_probe_retry_handlers(self):
        def stop(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
        handler = signal.signal(signal.SIGTERM, upgrade.terminated)
        try:
            for probe in (lambda: upgrade.wait_for(stop, 1, 'probe'), lambda: upgrade.inference('codex')):
                with self.subTest(probe=probe), patch.object(upgrade, 'call', side_effect=stop), \
                        patch.object(upgrade.time, 'sleep', side_effect=AssertionError('SIGTERM was swallowed')), \
                        self.assertRaises(upgrade.Terminated):
                    probe()
        finally:
            signal.signal(signal.SIGTERM, handler)

    def test_upgrade_deferrals_and_switch_exceptions(self):
        for case in ('baseline codex unavailable', 'baseline claude unavailable', 'unknown ABI', 'config changed', 'smoke failure', 'SIGTERM', 'success'):
            with self.subTest(case), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                opt, dropins, config = root / 'opt', root / 'dropins', root / 'config.yaml'
                (opt / '8.1.12').mkdir(parents=True)
                (opt / '8.1.12/cli-proxy-api').write_bytes(b'old')
                dropins.mkdir()
                (dropins / 'zz-gateway-8.1.12.conf').write_text(selector('8.1.12'))
                config.write_bytes(b'edited' if case == 'config changed' else b'original')
                (root / 'backup/config').mkdir(parents=True)
                (root / 'backup/config/config.yaml').write_bytes(b'original')
                before = {'config_sha256': hashlib.sha256(b'original').hexdigest(), 'models': set(),
                          'inference': {p: case != f'baseline {p} unavailable' for p in upgrade.SMOKE_MODELS}}
                state = {}
                notify, backup, prune = Mock(), Mock(return_value=root / 'backup'), Mock()
                def smoke(version, *_):
                    if version == '8.1.21':
                        if case == 'smoke failure':
                            raise upgrade.StepError('probe failed')
                        if case == 'SIGTERM':
                            os.kill(os.getpid(), signal.SIGTERM)
                for name, value in dict(OPT=opt, DROPINS=dropins, CONFIG=config).items():
                    stack.enter_context(patch.object(upgrade, name, value))
                for name, value in dict(load_state=Mock(return_value=state), base_selector=Mock(return_value=('8.1.11', ARGS)),
                        running_version=Mock(return_value='8.1.12'), fetch=Mock(return_value=b'[]'),
                        choose_release=Mock(return_value=('8.1.21', {})), download=Mock(return_value=b'new'),
                        load_yaml=Mock(return_value={}), plugin_abi=Mock(return_value=1),
                        precheck=Mock(return_value=['plugin ABI unknown'] if case == 'unknown ABI' else []),
                        install=Mock(return_value=opt / '8.1.21/cli-proxy-api'), check_version_output=Mock(),
                        watcher=Mock(), baseline=Mock(return_value=before), backup=backup,
                        restart=Mock(), smoke=Mock(side_effect=smoke), notify=notify, prune=prune,
                        validate=Mock(return_value={'moves': 'failed claude move releases pin'}),
                        tested_by_dashboard=Mock(return_value={'signin': True, 'moves': False})).items():
                    stack.enter_context(patch.object(upgrade, name, value))
                handler = signal.signal(signal.SIGTERM, upgrade.terminated)
                stack.callback(signal.signal, signal.SIGTERM, handler)
                args = SimpleNamespace(min_age_hours=0, version=None, dry_run=False, stage_only=False)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(upgrade.upgrade(args), 0)
                active = upgrade.current_version(upgrade.read_dropins())
                self.assertEqual(active, '8.1.21' if case == 'success' else '8.1.12')
                if case in ('smoke failure', 'SIGTERM'):
                    self.assertEqual(state['rejected'], ['8.1.21'])
                    self.assertEqual([c.args[0] for c in upgrade.smoke.call_args_list], ['8.1.21', '8.1.12'])
                    self.assertEqual(notify.call_args.args[1], 'rolled_back')
                elif case == 'success':
                    prune.assert_called_once()
                    # A failed validation leaves only its feature off; the switch still happens.
                    upgrade.validate.assert_called_once_with('8.1.21', opt / '8.1.21/cli-proxy-api')
                    self.assertTrue(notify.call_args.args[4].endswith(
                        'smoke test passed · dashboard moves off until validated '
                        '(moves check failed claude move releases pin)'))
                else:
                    self.assertNotIn('rejected', state)
                    notify.assert_not_called()
                    upgrade.restart.assert_not_called()

    def test_validate_records_passes_and_reports_failures(self):
        signin_pass = '{"gateway": {"version": "8.1.29"}, "idle_pro_to_free": {"passed": 1, "failed": 0}, "ok": true}'
        moves_pass = 'PASS codex move releases pin\nPASS claude move releases pin\n'
        result = lambda code, out: subprocess.CompletedProcess([], code, out, '')
        for case, existing, outputs, failures, recorded in (
                ('both pass', None, (result(0, signin_pass), result(0, moves_pass)), {},
                 {'signin': ['8.1.29'], 'moves': ['8.1.29']}),
                ('corrupt file, sign-in skipped', '{not json', (result(0, 'SKIP: loopback port 18417 is in use'),
                 result(0, moves_pass)), {'signin': 'no result (exit 0)'}, {'moves': ['8.1.29']}),
                ('sign-in check fails', None, (result(1, signin_pass.replace('"failed": 0', '"failed": 2')),
                 result(0, moves_pass)), {'signin': 'failed idle_pro_to_free'}, {'moves': ['8.1.29']}),
                ('moves check fails', '{"signin": ["8.1.28"]}', (result(0, signin_pass),
                 result(1, 'PASS codex move releases pin\nFAIL claude move releases pin\n')),
                 {'moves': 'failed claude move releases pin'}, {'signin': ['8.1.28', '8.1.29']}),
                ('harness crashes', None, (subprocess.TimeoutExpired('systemd-run', 360), result(0, moves_pass)),
                 {'signin': 'crashed (TimeoutExpired)'}, {'moves': ['8.1.29']}),
                ('already recorded', '{"signin": ["8.1.29"], "moves": ["8.1.29"]}', (), {},
                 {'signin': ['8.1.29'], 'moves': ['8.1.29']})):
            with self.subTest(case), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                path, signin, server = root / 'validated.json', root / 'signin.py', root / 'server.py'
                signin.write_text("TESTED_GATEWAYS = ('8.1.23',)\n")
                server.write_text("MOVE_TESTED_GATEWAYS = ('8.1.23',)\n")
                if existing:
                    path.write_text(existing)
                run = Mock(side_effect=outputs)
                stack.enter_context(patch.object(upgrade, 'run', run))
                stack.enter_context(patch.dict(upgrade.FEATURES, signin=(
                    *upgrade.FEATURES['signin'][:1], (signin, 'TESTED_GATEWAYS'), *upgrade.FEATURES['signin'][2:]),
                    moves=(*upgrade.FEATURES['moves'][:1], (server, 'MOVE_TESTED_GATEWAYS'), *upgrade.FEATURES['moves'][2:])))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(upgrade.validate('8.1.29', Path('/opt/cliproxyapi/8.1.29/cli-proxy-api'),
                                                      path=path), failures)
                self.assertEqual(upgrade.load_validated(path), recorded)
                self.assertEqual(run.call_count, len(outputs))
                if outputs:  # the dashboard reads it as cliproxyapi
                    self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                for call in run.call_args_list:  # run unprivileged, never from the checkout's own tests
                    self.assertIn('--property=DynamicUser=yes', call.args)
                    self.assertIn('--binary', call.args)
                self.assertEqual(upgrade.tested_by_dashboard('8.1.29', path),
                                 {f: '8.1.29' in recorded.get(f, []) for f in upgrade.FEATURES})
                self.assertEqual(upgrade.tested_by_dashboard('8.1.23', path), {'signin': True, 'moves': True})

    def test_validate_command_and_daily_retry_validate_the_running_version(self):
        for case in ('--validate', 'no newer release'):
            with self.subTest(case), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                lock = Path(directory) / 'lock'
                validate = Mock(return_value={})
                for name, value in dict(LOCK=lock, validate=validate, running_version=Mock(return_value='8.1.29'),
                                        load_state=Mock(return_value={}), read_dropins=Mock(return_value={}),
                                        base_selector=Mock(return_value=None), fetch=Mock(return_value=b'[]'),
                                        current_version=Mock(return_value='8.1.29')).items():
                    stack.enter_context(patch.object(upgrade, name, value))
                stack.enter_context(patch.object(upgrade.os, 'geteuid', return_value=0))
                stack.enter_context(patch.object(upgrade.signal, 'signal'))
                stack.enter_context(patch('sys.argv', ['upgrade-gateway.py'] + (
                    ['--validate'] if case.startswith('--validate') else [])))
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(upgrade.main(), 0)
                validate.assert_called_once_with('8.1.29', upgrade.OPT / '8.1.29/cli-proxy-api')

    def test_watcher_configures_desktop_socket(self):
        user = SimpleNamespace(pw_name='operator', pw_uid=1234, pw_gid=1234, pw_dir='/home/operator')
        import site_config
        with patch.object(site_config, 'desktop', return_value=user):
            module = upgrade.watcher()
        self.assertEqual(module.SOCKET, Path(user.pw_dir) / '.codex/app-server-control/app-server-control.sock')

    def test_prune_keeps_current_two_previous_newer_and_referenced(self):
        switched = upgrade.apply_plan(LIVE | {'zz-gateway-8.1.21.conf.staged': selector('8.1.21')},
                                      upgrade.switch_plan(LIVE | {'zz-gateway-8.1.21.conf.staged': selector('8.1.21')},
                                                          '8.1.12', '8.1.21'))
        installed = ['7.3.11', '8.0.7', '8.0.43', '8.0.47', '8.0.79', '8.1.12', '8.1.21', '8.1.30']
        for case, dropins, versions, files in (
                ('live after 8.1.21', switched, ['7.3.11', '8.0.7', '8.0.43', '8.0.47'],
                 ['model-catalog-updates.conf', 'zz-gateway-8.0.43.conf.staged', 'zz-gateway-8.0.47.conf.rollback-8.0.79']),
                ('other drop-in references 8.0.7', switched | {'debug.conf': '[Service]\nExecStartPre=/opt/cliproxyapi/8.0.7/x\n'},
                 ['7.3.11', '8.0.43', '8.0.47'],
                 ['model-catalog-updates.conf', 'zz-gateway-8.0.43.conf.staged', 'zz-gateway-8.0.47.conf.rollback-8.0.79'])):
            with self.subTest(case):
                self.assertEqual(upgrade.prune_plan(installed, dropins, '8.1.21'), (versions, files))

    def test_precheck_decision(self):
        tags = b'yaml:"routing"yaml:"retry"yaml:"request-retry,omitempty"routing.retry.max-retry-interval'
        current = dict(version='8.1.12', abi=1,
                       binary=tags + b'yaml:"old-key"unsupported config-version (expected 8)')
        config = {'config-version': 8, 'routing': {'retry': {'request-retry': 5, 'max-retry-interval': 45}},
                  'plugins': {'configs': {'fast-mode-policy': {'audit': False}}}, 'old-key': 1}
        same = dict(current, version='8.1.21')
        for case, new, expected in (
                ('compatible', same, []),
                ('major bump', dict(same, version='9.0.0'), ['major version change']),
                ('config version', dict(same, binary=current['binary'].replace(b'expected 8', b'expected 9')),
                 ['config-version change']),
                ('removed keys', dict(same, binary=current['binary'].replace(b'yaml:"old-key"', b'').replace(
                    b'routing.retry.max-retry-interval', b'')),
                 ['config keys no longer recognised: old-key, routing.retry.max-retry-interval']),
                ('abi change', dict(same, abi=2), ['plugin ABI change']),
                ('abi unknown', dict(same, abi=None), ['plugin ABI unknown'])):
            with self.subTest(case):
                self.assertEqual(upgrade.precheck(config, current, new), expected)

    def test_events_deduplicate_repeated_refusals(self):
        state = {}
        self.assertTrue(upgrade.record_event(state, 'manual_needed', '8.1.12', '8.1.21', 'manual', 1))
        self.assertFalse(upgrade.record_event(state, 'manual_needed', '8.1.12', '8.1.21', 'manual', 2))
        self.assertTrue(upgrade.record_event(state, 'upgraded', '8.1.12', '8.1.21', 'done', 3))
        self.assertTrue(upgrade.record_event(state, 'upgraded', '8.1.12', '8.1.21', 'done', 4))
        self.assertEqual([e['outcome'] for e in state['events']], ['manual_needed', 'upgraded', 'upgraded'])
        self.assertEqual(len({e['id'] for e in state['events']}), 3)


if __name__ == '__main__':
    unittest.main()
