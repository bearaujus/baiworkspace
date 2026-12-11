"""Workspace schema boundaries and restartable single-step upgrades."""
import io
import json
import tempfile
import unittest
from unittest.mock import patch

from bai import __version__, core, memory
from bai.cli import main
from bai.core import Error, Workspace, read_json, write_json
from bai.upgrade import SOURCE, TARGET, upgrade


class ReleaseVersionTests(unittest.TestCase):
    def test_stable_version_matches_the_workspace_and_upgrade_step(self):
        self.assertRegex(__version__, r'^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$')
        self.assertEqual(int(__version__.split('.')[0]), core.SCHEMA)
        self.assertEqual((SOURCE, TARGET), (core.SCHEMA - 1, core.SCHEMA))


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ws = Workspace(temp.name)
        self.ws.init()
        self.ws.create('knowledge', 'guide', 'Binding guide')
        self.ws.create_topic('books', 'Books', 'Repair bindings')
        self.ws.create('tasks', 'folio', 'Repair folio')
        self.old = self.ws.record('tasks', 'folio')
        for key in ('related_tasks', 'done_when', 'waiting_on', 'topic', 'historical', 'origin'):
            del self.old[key]
        self.old.update(schema_version=1, status='waiting', summary='User must attach a photo.')
        self.old['reviewed'] = memory.review_hashes(self.ws, 'tasks', self.old)
        write_json(self.ws.record_path('tasks', 'folio'), self.old)
        for rel in ('workspace.json', 'bindings.json', 'knowledge/guide.json'):
            path = self.ws.path(rel)
            record = read_json(path)
            record['schema_version'] = 1
            if rel == 'workspace.json':
                record['topics']['books']['schema_version'] = 1
            write_json(path, record)
        self.kept = ['tasks/folio.md', 'knowledge/guide.md', 'preferences.md',
                     'history/prior.json', 'artifacts/receipt.txt', 'tools/operator.txt']
        for rel in self.kept[-3:]:
            self.ws.path(rel).write_bytes(b'preserve this original fixture')

    def cli(self, *args):
        with patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', new_callable=io.StringIO) as err:
            code = main(['--root', str(self.ws.root), '--json', *args])
        return code, json.loads((err if code else out).getvalue())

    def test_explicit_upgrade_preserves_data_and_previous_reviews(self):
        before = {rel: self.ws.path(rel).read_bytes() for rel in self.kept}
        for command in ('init', 'status', 'context', 'doctor'):
            code, result = self.cli(command)
            self.assertEqual(code, 2)
            self.assertIn('upgrade', result['error'])
        code, result = self.cli('upgrade')
        self.assertEqual(code, 0)
        self.assertEqual(result['records'], {'tasks': 1, 'knowledge': 1, 'topics': 1})
        task = self.ws.record('tasks', 'folio')
        self.assertEqual((task['revision'], task['updated']), (2, self.old['updated']))
        self.assertEqual((task['topic'], task['done_when'], task['waiting_on']), (None, '', 'unknown'))
        self.assertEqual(task['reviewed'], memory.review_hashes(self.ws, 'tasks', task))
        for kind, name in [('tasks', 'folio'), ('knowledge', 'guide'), ('topics', 'books')]:
            self.assertEqual(self.ws.record(kind, name)['schema_version'], 2)
            self.assertEqual(read_json(self.ws.path(f'history/{kind}-{name}-r1.json'))['schema_version'], 1)
        self.assertEqual(read_json(self.ws.path('history/tasks-folio-r1.json')), self.old)
        self.assertEqual({rel: self.ws.path(rel).read_bytes() for rel in self.kept}, before)
        self.assertFalse(upgrade(self.ws)['upgraded'])
        self.assertEqual(self.ws.record('tasks', 'folio'), task)
        self.assertEqual(self.cli('context', '--query', "What's waiting on me?")[1]['results'][0]['waiting_on'], 'unknown')

    def test_restart_after_partial_write_does_not_duplicate_history(self):
        bindings = self.ws.path('bindings.json')
        def interrupted(path, value):
            if path == bindings:
                raise OSError('simulated interruption')
            write_json(path, value)
        with patch('bai.upgrade.write_json', side_effect=interrupted), self.assertRaises(OSError):
            upgrade(self.ws)
        self.assertIn('upgrade', self.cli('status')[1]['error'])
        with self.assertRaisesRegex(Error, 'upgrade'):
            self.ws.record('tasks', 'folio')
        self.assertTrue(upgrade(self.ws)['upgraded'])
        self.assertEqual(self.ws.record('tasks', 'folio')['revision'], 2)
        self.assertEqual(len(list(self.ws.path('history').glob('tasks-folio-*.json'))), 1)

    def test_invalid_input_and_lock_fail_before_mutation(self):
        with self.ws.write_lock(), self.assertRaisesRegex(Error, 'busy'):
            upgrade(self.ws)
        path = self.ws.record_path('knowledge', 'guide')
        original = read_json(path)
        write_json(path, {**original, 'schema_version': 9})
        with self.assertRaisesRegex(Error, 'schema 1'):
            upgrade(self.ws)
        self.assertEqual(read_json(self.ws.path('workspace.json'))['schema_version'], 1)
        self.assertEqual(read_json(self.ws.record_path('tasks', 'folio')), self.old)
        self.assertFalse(self.ws.path('history/tasks-folio-r1.json').exists())

    def test_upgrade_retains_populated_fields_and_preexisting_drift(self):
        record = {**self.old, 'topic': 'books', 'done_when': 'Receipt inspected.', 'waiting_on': 'user',
                  'summary': 'Changed since the previous review.'}
        write_json(self.ws.record_path('tasks', 'folio'), record)
        upgrade(self.ws)
        task = self.ws.record('tasks', 'folio')
        for name in ('topic', 'done_when', 'waiting_on', 'reviewed'):
            self.assertEqual(task[name], record[name])
        self.assertNotEqual(task['reviewed'], memory.review_hashes(self.ws, 'tasks', task))

    def test_conflicting_history_is_preserved_and_blocks_upgrade(self):
        path = self.ws.path('history/tasks-folio-r1.json')
        write_json(path, {**self.old, 'title': 'A different revision'})
        before = path.read_bytes()
        with self.assertRaisesRegex(Error, 'history conflicts'):
            upgrade(self.ws)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(read_json(self.ws.path('workspace.json'))['schema_version'], 1)
        self.assertEqual(read_json(self.ws.record_path('tasks', 'folio')), self.old)

    def test_release_only_accepts_the_immediately_preceding_schema(self):
        cfg = read_json(self.ws.path('workspace.json'))
        with patch.object(core, 'SCHEMA', 5):
            with self.assertRaisesRegex(Error, 'schema 2'):
                self.ws.require()
        with patch.multiple('bai.upgrade', SOURCE=4, TARGET=5, SCHEMA=5):
            with self.assertRaisesRegex(Error, 'schema 2'):
                upgrade(self.ws)
        write_json(self.ws.path('workspace.json'), {**cfg, 'schema_version': 5})
        with self.assertRaisesRegex(Error, 'only workspace schema 1 to 2'):
            upgrade(self.ws)
        self.assertEqual(read_json(self.ws.path('workspace.json'))['schema_version'], 5)

    def test_preflight_rejects_unresolvable_topic_links_before_writing(self):
        cfg = read_json(self.ws.path('workspace.json'))
        for field, values in [('requirements', ['missing-guide']), ('reference_repos', ['missing-repo'])]:
            with self.subTest(field=field):
                topic = {**cfg['topics']['books'], field: values}
                broken = {**cfg, 'topics': {'books': topic}}
                write_json(self.ws.path('workspace.json'), broken)
                with self.assertRaises(Error):
                    upgrade(self.ws)
                self.assertEqual(read_json(self.ws.path('workspace.json')), broken)
                self.assertEqual(read_json(self.ws.record_path('tasks', 'folio')), self.old)
        write_json(self.ws.path('workspace.json'), cfg)
        write_json(self.ws.record_path('tasks', 'folio'), {**self.old, 'topic': 'missing-topic'})
        with self.assertRaises(Error):
            upgrade(self.ws)
        self.assertEqual(read_json(self.ws.path('workspace.json')), cfg)
