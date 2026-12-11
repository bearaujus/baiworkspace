import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bai import memory
from bai.cli import main
from bai.core import Workspace


class ContextBriefTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ws = Workspace(Path(temporary.name))
        self.ws.init()
        for name in ('scanner-manual', 'document-worker', 'shipping-ui'):
            checkout = self.ws.root / name
            checkout.mkdir()
            self.ws.register_repo(name, checkout)

    def brief(self, query='', **options):
        return memory.context(self.ws, query, **options)

    def add_topic(self, name='document-import', aliases=('paper trail',)):
        self.ws.create_topic(name, 'Document intake', 'Restore scanner jobs and publish resulting documents.',
                             aliases, ['scanner-manual'], ['document-worker'], ['read-only-manual'])

    def add_requirement(self):
        self.ws.create('knowledge', 'read-only-manual', 'Scanner manual is a reference',
                       ['scanner-manual', 'document-worker'], memory_kind='preference')
        source = self.ws.root / 'scanner-manual' / 'guide.md'
        source.write_text('Examples are maintained as reference material.', encoding='utf-8')
        self.ws.update('knowledge', 'read-only-manual', {
            'summary': 'Read examples in scanner-manual and apply fixes in document-worker.',
            'status': 'current', 'sources': ['scanner-manual:guide.md'],
        }, 1)
        memory.checkpoint(self.ws, 'knowledge', 'read-only-manual', 2)
        return source

    def add_wait(self, name, title, *, topic=None, waiting_on=None, **fields):
        token = self.ws.open_set(self.ws.records('tasks')[0], topic) if topic else None
        self.ws.create('tasks', name, title, ['document-worker'], topic=topic, waiting_on=waiting_on,
                       expected_open_set=token)
        return self.ws.update('tasks', name, {'status': 'waiting', **fields}, 1)

    def test_linked_waits_remain_distinct_and_prioritize_recorded_owner(self):
        self.add_wait('scan-repair', 'Restore damaged scan', waiting_on='user', scope='Repair the scanner import.',
                      verification='Passed offline fixture checks.', next_step='Recheck the original scan.')
        self.ws.path('tasks/scan-repair.md').write_text(
            'The user must attach the original scan before live verification.', encoding='utf-8')
        self.add_wait('publish-queue', 'Publish scan catalog', waiting_on='external', related_tasks=['scan-repair'],
                      next_step='Poll the background publish job for its receipt.')
        for query in ('What’s waiting on me?', 'Is there anything I need to send you?',
                      'Do you need anything from me before you can finish?'):
            with self.subTest(query=query):
                packet = self.brief(query)
                self.assertEqual([row['id'] for row in packet['results']], ['scan-repair', 'publish-queue'])
                self.assertEqual(packet['waiting_on_counts'], {'user': 1, 'external': 1, 'unknown': 0})
                self.assertEqual(packet['resume'], {'candidate_count': 2, 'needs_choice': False})
                self.assertEqual(packet['results'][0]['waiting_on'], 'user')

    def test_waits_in_one_topic_include_roles_and_a_sourced_stale_requirement(self):
        source = self.add_requirement()
        self.add_topic()
        self.add_wait('scan-repair', 'Restore damaged scan', topic='document-import', waiting_on='user',
                      done_when='Verify the original scan imports.', next_step='User sends the damaged scan.')
        self.add_wait('publish-queue', 'Publish scan catalog', topic='document-import', waiting_on='external',
                      related_tasks=['scan-repair'], next_step='Poll the publish receipt.')
        source.write_text('Examples were changed.', encoding='utf-8')
        packet = self.brief('What’s waiting on me?')
        self.assertEqual(packet['topic'], 'document-import')
        self.assertEqual([row['id'] for row in packet['results'][:2]], ['scan-repair', 'publish-queue'])
        role_row, requirement = packet['results'][2:4]
        self.assertEqual(role_row['reference_repos'], ['scanner-manual'])
        self.assertEqual(role_row['implementation_repos'], ['document-worker'])
        self.assertTrue(requirement['requirement'])
        self.assertEqual(requirement['sources'], ['scanner-manual:guide.md'])
        self.assertIn('changed', requirement['review_needed'])
        self.assertLessEqual(len(json.dumps(packet, ensure_ascii=False, indent=2)) + 1, 4000)

        short = self.brief('What’s waiting on me?', limit=1, budget=2000)
        self.assertEqual(len(short['results']), 1)
        self.assertEqual(short['results'][0]['id'], 'scan-repair')
        self.assertEqual(short['requirements'], {'count': 1, 'review_needed': 1, 'inspect': 'topic show document-import'})
        self.assertEqual(short['omitted'], 3)
        self.assertIn('read-only-manual', short['warnings'][0])

    def test_resume_from_another_repo_and_recurrence_use_the_same_topic(self):
        self.add_requirement()
        self.add_topic()
        self.add_wait('scan-repair', 'Restore damaged scan', topic='document-import', waiting_on='user',
                      scope='Prepare a local fix and verify the damaged scan.',
                      done_when='The damaged scan imports in a live run.',
                      verification='Offline fixture checks passed.', next_step='User sends the damaged scan.')
        self.add_wait('publish-queue', 'Publish scan catalog', topic='document-import', waiting_on='external',
                      next_step='Poll the publish receipt.')
        for query in ('Could we pick up the damaged scan?', 'Fix the damaged scan again',
                      'Where did we leave off with the damaged scan?'):
            with self.subTest(query=query):
                packet = self.brief(query, repo='shipping-ui')
                self.assertEqual(packet['topic'], 'document-import')
                self.assertEqual(packet['results'][0]['id'], 'scan-repair')
                self.assertFalse(packet['resume']['needs_choice'])
        self.ws.update('tasks', 'scan-repair', {'status': 'complete'}, 2)
        packet = self.brief('The damaged scan fails again', repo='shipping-ui')
        self.assertEqual(packet['results'][0]['id'], 'scan-repair')
        self.assertTrue(packet['results'][0]['historical'])
        self.assertIn('publish-queue', [row['id'] for row in packet['results'][1:]])
        self.assertEqual(packet['resume']['candidate_count'], 1)
        self.assertFalse(packet['resume']['needs_choice'])
        self.ws.update('tasks', 'publish-queue', {'status': 'complete'}, 2)
        packet = self.brief('The damaged scan fails again', repo='shipping-ui')
        self.assertEqual(packet['resume']['candidate_count'], 0)

    def test_topic_aliases_scope_and_token_do_not_depend_on_matching_task(self):
        self.add_requirement()
        self.add_topic()
        self.add_topic('shipping-audit', ('parcel audit',))
        packet = self.brief('Set up a fresh paper trail for next week', repo='shipping-ui')
        self.assertEqual(packet['topic'], 'document-import')
        self.assertEqual(packet['open_set'], self.ws.open_set([], 'document-import'))
        self.assertEqual(packet['resume']['candidate_count'], 0)
        packet = self.brief('Can we continue paper trail and parcel audit?', limit=1)
        self.assertIsNone(packet['topic'])
        self.assertEqual(packet['topic_candidate_count'], 2)
        self.assertTrue(packet['resume']['needs_choice'])
        self.assertEqual(packet['omitted'], 1)
        self.assertEqual(self.brief(topic='paper trail')['topic'], 'document-import')

    def test_tight_continuation_brief_keeps_all_three_task_choices(self):
        source = self.add_requirement()
        self.add_topic('transfers')
        titles = ('Repair intake', 'Reconcile staging', 'Verify export')
        for index, title in enumerate(titles):
            self.add_wait(f'item-{index}', title, topic='transfers',
                          scope=f'{title} for this transfer. ' * 30,
                          verification='Checked part of the pipeline. ' * 30,
                          done_when=f'{title} succeeds on today’s batch. ' * 30,
                          next_step=f'{title} on the fixture. ' * 30)
        source.write_text('Examples were changed.', encoding='utf-8')
        packet = self.brief('continue', topic='transfers', limit=3, budget=2000)
        self.assertEqual(packet['resume'], {'candidate_count': 3, 'needs_choice': True})
        self.assertEqual({row['id']: row['title'] for row in packet['results']},
                         {f'item-{index}': title for index, title in enumerate(titles)})
        self.assertTrue(all(row.get('done_when') for row in packet['results']))
        self.assertGreater(packet['omitted'], 0)
        self.assertIn('read-only-manual', packet['warnings'][0])
        self.assertEqual(packet['requirements']['inspect'], 'topic show transfers')
        self.assertLessEqual(len(json.dumps(packet, ensure_ascii=False, indent=2)) + 1, 2000)

    def test_repo_only_brief_does_not_search_unrelated_narratives(self):
        self.ws.create('tasks', 'unrelated', 'Audit parcel receipts', ['shipping-ui'])
        with patch('bai.memory.brief_body', side_effect=AssertionError('Unexpected narrative read')):
            packet = self.brief(repo='scanner-manual')
        self.assertEqual([row['id'] for row in packet['results']], ['scanner-manual'])

    def test_missing_owner_is_not_guessed_from_handoff_text(self):
        self.add_wait('repair', 'Repair scan', next_step='Please provide the original scan.')
        self.ws.path('tasks/repair.md').write_text('The provider must finish processing.', encoding='utf-8')
        packet = self.brief('What do I need to provide?')
        self.assertEqual(packet['results'][0]['waiting_on'], 'unknown')
        self.assertEqual(packet['waiting_on_counts'], {'user': 0, 'external': 0, 'unknown': 1})

    def cli_brief(self, query, *args):
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(main(['--root', str(self.ws.root), 'context', '--json',
                                   '--query', query, *args]), 0)
        return json.loads(output.getvalue())

    def test_daily_handoff_survives_common_aliases_and_keeps_evidence(self):
        self.ws.create('knowledge', 'intake-guide', 'Intake workflow', memory_kind='procedure')
        self.ws.update('knowledge', 'intake-guide', {'status': 'current'}, 1)
        self.add_wait('books', 'Library folio imports', learnings=['intake-guide'], tools=['csv-summary'],
                      deployment='Red and blue were accepted. Green was never sent.',
                      verification='Read back both receipts. Green passed local checks.',
                      next_step='Check green for a receipt before retrying.')
        for i in range(6):
            name = f'archive-{i}'
            self.ws.create('tasks', name, f'Past import run {i}', aliases=['imports'])
            self.ws.update('tasks', name, {'historical': True, 'status': 'complete'}, 1)
        for budget in (2000, 4000):
            packet = self.cli_brief('continue the library folio imports', '--budget', str(budget))
            lead = packet['results'][0]
            self.assertEqual(lead['id'], 'books')
            self.assertIn('Green was never sent', lead['deployment'])
            self.assertIn('both receipts', lead['verification'])
            self.assertIn('Check green', lead['next_step'])
            self.assertEqual(lead['narrative'], '.bai/tasks/books.md')
            self.assertLessEqual(len(json.dumps(packet, ensure_ascii=False, indent=2)) + 1, budget)
        self.assertEqual([r['id'] for r in packet['results'][:3]], ['books', 'intake-guide', 'csv-summary'])
        self.assertEqual(self.cli_brief('show archive-2')['results'][0]['id'], 'archive-2')
        self.assertTrue(self.cli_brief('history of imports')['results'][0]['historical'])

    def test_subject_waits_do_not_turn_into_inventory_or_invent_an_owner(self):
        self.add_wait('books', 'Library folio imports',
                      next_step='Check for a pending provider job before sending.',
                      verification='Previously the user had to provide the file.')
        self.ws.path('tasks/books.md').write_text(
            '## Earlier investigation\nThe user must send the original file.', encoding='utf-8')
        self.add_wait('parcels', 'Prepare shipping labels', waiting_on='external', related_tasks=['books'])
        self.add_wait('clay', 'Kiln imports', waiting_on='user')
        packet = self.cli_brief("What's still blocked on the library imports?")
        self.assertEqual([(r['id'], r['waiting_on']) for r in packet['results']], [('books', 'unknown')])
        missing = self.cli_brief("What's blocked on the amber lighthouse?")
        self.assertEqual(missing['resume']['candidate_count'], 0)
        self.assertEqual(missing['results'], [])
        inventory = self.cli_brief("What's waiting on me?", '--limit', '1')
        self.assertEqual(inventory['resume']['candidate_count'], 3)
        self.assertEqual(inventory['resume']['omitted_candidates'], 2)

    def test_named_wait_within_a_topic_only_returns_the_matching_task(self):
        self.add_requirement()
        self.add_topic()
        self.add_wait('damaged', 'Restore damaged scans', topic='document-import')
        self.add_wait('publish', 'Publish catalog', topic='document-import')
        packet = self.cli_brief("What's blocked on damaged scans?", '--topic', 'paper trail')
        self.assertEqual([r['id'] for r in packet['results'] if r['kind'] == 'task'], ['damaged'])
        packet = self.cli_brief("What's blocked on paper trail?")
        self.assertEqual(packet['resume']['candidate_count'], 2)

    def test_repo_narrative_precedes_remote_title_but_allows_cross_repo_recall(self):
        self.add_wait('catalog', 'Reconcile catalog')
        self.ws.path('tasks/catalog.md').write_text('The missing folio is moonstone.', encoding='utf-8')
        self.ws.create('tasks', 'moonstone-transfer', 'Moonstone transfer', ['shipping-ui'])
        self.ws.create('tasks', 'rare-clay', 'Porcelain kiln', ['shipping-ui'])
        for subject, expected in [('moonstone', 'catalog'), ('porcelain kiln', 'rare-clay')]:
            packet = self.cli_brief(subject, '--repo', 'document-worker')
            self.assertEqual(packet['results'][0]['id'], expected)

    def test_guidance_from_completed_work_precedes_generic_history(self):
        self.ws.create('knowledge', 'house-style', 'House style', memory_kind='preference')
        self.ws.update('knowledge', 'house-style', {'status': 'current', 'summary': 'Use initials in captions.'}, 1)
        self.ws.create('tasks', 'exhibit', 'Agree how to credit artists on gallery labels')
        self.ws.update('tasks', 'exhibit', {'status': 'complete', 'learnings': ['house-style']}, 1)
        self.ws.create('knowledge', 'frame-guide', 'Hanging gallery frames', memory_kind='procedure')
        self.ws.update('knowledge', 'frame-guide', {'status': 'current'}, 1)
        self.ws.path('knowledge/house-style.md').write_text(
            'For restored frescoes, credit the original painter.', encoding='utf-8')
        self.ws.create('tasks', 'restoration', 'Inventory restored frescoes')
        self.ws.create('tasks', 'old-frame', 'Historic display', aliases=['frames', 'gallery'])
        self.ws.update('tasks', 'old-frame', {'historical': True, 'status': 'complete'}, 1)
        for query, expected in [('What did we agree about gallery labels?', 'house-style'),
                                ('How do I hang gallery frames?', 'frame-guide'),
                                ('What do I need to do to hang gallery frames?', 'frame-guide'),
                                ('What did we agree about restored frescoes?', 'house-style')]:
            packet = self.cli_brief(query)
            self.assertEqual(packet['results'][0]['id'], expected)
            self.assertNotIn('restoration', [row['id'] for row in packet['results']])
            if expected == 'house-style':
                self.assertEqual(packet['results'][1]['id'], 'exhibit')

    def test_wait_for_a_finished_task_excludes_similarly_named_pending_work(self):
        self.add_wait('south', 'South export')
        self.add_wait('north', 'North export')
        self.ws.update('tasks', 'north', {'status': 'complete'}, 2)
        packet = self.cli_brief("What's blocked on the north export?")
        self.assertEqual(packet['results'], [])
        self.assertEqual(packet['resume']['candidate_count'], 0)
        self.assertEqual(self.cli_brief("What's blocked on exports for south?")['results'][0]['id'], 'south')

    def test_topic_rule_leads_and_keeps_its_review_warning_once(self):
        source = self.add_requirement()
        self.add_topic()
        self.add_wait('restore', 'Restore scan', topic='document-import')
        self.add_wait('shipping', 'Repair scanner manual', next_step='Publish with the shipping UI.')
        source.write_text('The reference instructions have changed.', encoding='utf-8')
        self.ws.create('knowledge', 'other-rule', 'Scanner manual rule', ['shipping-ui'], memory_kind='preference')
        self.ws.update('knowledge', 'other-rule', {'status': 'current', 'aliases': ['scanner manual']}, 1)
        for query, options in [('What did we agree about the scanner manual?', ('--topic', 'paper trail')),
                               ('What did we agree about the paper trail scanner manual?', ())]:
            with self.subTest(query=query):
                packet = self.cli_brief(query, *options)
                ids = [row['id'] for row in packet['results']]
                self.assertEqual(ids[0], 'read-only-manual')
                self.assertEqual(ids.count('read-only-manual'), 1)
                self.assertNotIn('other-rule', ids)
                self.assertNotIn('shipping', ids)
                self.assertTrue(packet['results'][0]['requirement'])
                self.assertIn('changed', packet['results'][0]['review_needed'])
                self.assertEqual(packet['requirements']['inspect'], 'topic show document-import')

    def test_imported_title_does_not_hide_current_narrative_on_resume(self):
        self.add_wait('folio', 'Inspect binding')
        self.ws.path('tasks/folio.md').write_text('The current material is vellum.', encoding='utf-8')
        self.ws.create('tasks', 'archive', 'Vellum restoration', ['document-worker'])
        self.ws.update('tasks', 'archive', {'status': 'complete', 'historical': True}, 1)
        packet = self.cli_brief('continue vellum', '--repo', 'document-worker')
        self.assertEqual(packet['results'][0]['id'], 'folio')
        self.assertEqual(packet['resume']['candidate_count'], 1)

    def test_guidance_can_follow_a_history_section_without_reviving_the_old_rule(self):
        self.ws.create('knowledge', 'layout', 'Display conventions', memory_kind='preference')
        self.ws.update('knowledge', 'layout', {'status': 'current'}, 1)
        self.ws.path('knowledge/layout.md').write_text(
            '# Layout\n## History\nPrint captions on cobalt paper.\n### Previous exhibit\nUse indigo.\n'
            '## Current agreement\nUse ivory paper for all captions.', encoding='utf-8')
        self.assertEqual(self.cli_brief('What did we agree about cobalt?')['results'], [])
        self.assertEqual(self.cli_brief('What did we agree about ivory?')['results'][0]['id'], 'layout')

    def test_blocking_question_preserves_the_subject_and_wait_inventory(self):
        self.add_wait('press', 'Prepare 印刷 proofs', waiting_on='user')
        self.add_wait('catalog', 'Publish catalog', waiting_on='external')
        for query in ("What's blocking 印刷?", "What's blocked on 印刷?"):
            with self.subTest(query=query):
                packet = self.cli_brief(query)
                self.assertEqual([row['id'] for row in packet['results']], ['press'])
                self.assertEqual(packet['waiting_on_counts'], {'user': 1, 'external': 0, 'unknown': 0})
        self.assertEqual(self.cli_brief("What's blocking 彫刻?")['resume']['candidate_count'], 0)

    def test_inferred_topic_keeps_an_equally_relevant_ungrouped_handoff(self):
        self.add_requirement()
        self.add_topic()
        self.add_wait('folio-north', 'Repair atlas binding', topic='document-import')
        self.add_wait('folio-south', 'Repair atlas binding')
        packet = self.cli_brief('continue atlas binding')
        self.assertIsNone(packet['topic'])
        self.assertTrue(packet['resume']['needs_choice'])
        self.assertEqual({r['id'] for r in packet['results'] if r['kind'] == 'task'}, {'folio-north', 'folio-south'})
        scoped = self.cli_brief('continue atlas binding', '--topic', 'paper trail')
        self.assertEqual([r['id'] for r in scoped['results'] if r['kind'] == 'task'], ['folio-north'])

    def test_tied_rules_are_choices_until_the_repository_is_identified(self):
        for name, repo, decision in [('north-rule', 'scanner-manual', 'Use initials.'),
                                     ('south-rule', 'shipping-ui', 'Use full names.')]:
            self.ws.create('knowledge', name, 'Caption credits', [repo], memory_kind='preference')
            self.ws.update('knowledge', name, {'status': 'current', 'summary': decision}, 1)
        question = 'What did we agree about caption credits?'
        packet = self.cli_brief(question)
        self.assertEqual(packet['guidance']['candidate_count'], 2)
        self.assertTrue(packet['guidance']['needs_choice'])
        self.assertEqual({r['id'] for r in packet['results']}, {'north-rule', 'south-rule'})
        self.assertEqual({repo for row in packet['results'] for repo in row['repos']}, {'scanner-manual', 'shipping-ui'})
        short = self.cli_brief(question, '--limit', '1', '--budget', '2000')
        self.assertEqual(short['guidance']['candidate_count'], 2)
        self.assertEqual(short['omitted'], 1)
        scoped = self.cli_brief(question, '--repo', 'scanner-manual')
        self.assertNotIn('guidance', scoped)
        self.assertEqual(scoped['results'][0]['id'], 'north-rule')
