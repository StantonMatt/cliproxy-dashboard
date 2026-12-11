"""Overlay of account-visible Codex models on the upstream gateway catalogs."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('watch_model_access', ROOT / 'scripts/watch-model-access.py')
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def upstream_entry(slug, **extra):
    return dict(id=slug, object='model', owned_by='openai', type='openai', display_name=slug,
                version=slug, context_length=1, max_completion_tokens=128000,
                thinking={'levels': ['low']}, supportedInputModalities=['text'], **extra)


def account_entry(slug, plans=('plus', 'pro', 'team')):
    return dict(slug=slug, display_name=slug.upper(), description='New model', context_window=272000,
                visibility='list', available_in_plans=list(plans),
                supported_reasoning_levels=[{'effort': 'low'}, {'effort': 'max'}],
                input_modalities=['text', 'image', 'audio'])


def upstream(*slugs):
    return {channel: [upstream_entry(slug) for slug in slugs] for channel in watch.CODEX_CHANNELS} | {
        'claude': [upstream_entry('claude-x')]}


class OverlayTests(unittest.TestCase):
    def test_merge_cases(self):
        cases = [
            # name, upstream slugs, client slugs, account slug, plans, channels, template, client added
            ('missing slug follows plans', ('gpt-6.2-astra', 'gpt-6.2-sol'), ('gpt-6.2-astra',), 'gpt-6.3-astra',
             ('plus', 'pro', 'business'), ['codex-team', 'codex-plus', 'codex-pro'], 'gpt-6.2-astra', True),
            ('newest sibling is the template', ('gpt-6.2-sol', 'gpt-6-astra', 'gpt-6.2-astra'), (), 'gpt-6.3-astra',
             ('pro',), ['codex-pro'], 'gpt-6.2-astra', True),
            ('no sibling uses the top model', ('gpt-6.2-sol', 'gpt-6-luna'), (), 'gpt-7-nova',
             ('free',), ['codex-free'], 'gpt-6.2-sol', True),
            ('unknown plans use every channel', ('gpt-6.2-astra',), (), 'gpt-6.3-astra',
             ('enterprise',), list(watch.CODEX_CHANNELS), 'gpt-6.2-astra', True),
            ('upstream already has it', ('gpt-6.3-astra', 'gpt-6.2-astra'), ('gpt-6.3-astra',), 'gpt-6.3-astra',
             ('pro',), [], None, False),
            ('only the client catalog lacks it', ('gpt-6.3-astra',), (), 'gpt-6.3-astra',
             ('pro',), [], None, True),
        ]
        for name, slugs, client_slugs, slug, plans, channels, template, client_added in cases:
            with self.subTest(name):
                models = upstream(*slugs)
                client = {'models': [{'slug': value, 'priority': 9} for value in client_slugs]}
                meta = account_entry(slug, plans)
                merged, merged_client, added = watch.overlay_catalogs(models, client, {slug: meta})
                self.assertEqual(models, upstream(*slugs), 'inputs stay untouched')
                self.assertEqual(merged['claude'], models['claude'])
                for channel in watch.CODEX_CHANNELS:
                    ids = [entry['id'] for entry in merged[channel]]
                    if channel not in channels:
                        self.assertEqual(merged[channel], models[channel])
                        continue
                    self.assertEqual(ids.count(slug), 1)
                    entry = merged[channel][ids.index(slug)]
                    self.assertEqual(ids[ids.index(slug) + 1], template)
                    self.assertEqual(entry, dict(upstream_entry(template), id=slug, display_name=slug.upper(),
                                                 description='New model', version=slug.rsplit('-', 1)[0],
                                                 context_length=272000, thinking={'levels': ['low', 'max']},
                                                 supportedInputModalities=['text', 'image', 'audio']))
                client_entries = [entry for entry in merged_client['models'] if entry['slug'] == slug]
                self.assertEqual(client_entries, [meta] if client_added else
                                 [{'slug': slug, 'priority': 9}])
                self.assertEqual(added, [slug] if channels or client_added else [])

    def test_gateway_rejection_or_wrong_source_is_a_failure(self):
        good = {'source': str(watch.CATALOG / 'models.json'), 'refreshed': True}
        codex = {'source': str(watch.CATALOG / 'codex_client_models.json'), 'refreshed': True}
        cases = [
            ('accepted, unrelated devin error', {'catalog': good, 'codex-catalog': codex,
                                                 'devin-catalog': {'error': 'offline'}}, None),
            ('rejected codex catalog', {'catalog': good, 'codex-catalog': dict(codex, error='bad')}, ValueError),
            ('config still uses upstream', {'catalog': dict(good, source=watch.UPSTREAM['models.json'][0]),
                                            'codex-catalog': codex}, ValueError),
        ]
        for name, catalogs, error in cases:
            with self.subTest(name), patch.object(watch, 'management', return_value={'catalogs': catalogs}):
                if error:
                    with self.assertRaises(error):
                        watch.refresh_router_catalogs()
                else:
                    watch.refresh_router_catalogs()

    def test_access_version_uses_newest_stable_release(self):
        cases = [('0.177.1', '0.178.0', '0.178.0'), ('0.177.1', '0.179.0-alpha.1', '0.177.1'),
                 ('0.177.1', '0.170.0', '0.177.1'), ('0.177.1', OSError(), '0.177.1')]
        for installed, latest, expected in cases:
            with self.subTest(latest=latest):
                result = latest if isinstance(latest, Exception) else None
                with patch.object(watch, 'request_json', side_effect=result,
                                  return_value={'version': latest}):
                    version, cache = watch.access_client_version(installed, {})
                self.assertEqual(version, expected)
                self.assertEqual(watch.access_client_version(installed, cache)[0], expected)
                # A later failed check keeps the last good release.
                with patch.object(watch, 'request_json', side_effect=OSError()):
                    kept, _ = watch.access_client_version(
                        installed, {'version': '0.178.0', 'checked_at': 0})
                self.assertEqual(kept, '0.178.0')


if __name__ == '__main__':
    unittest.main()
