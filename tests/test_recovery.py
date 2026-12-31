"""Active recovery, explicit thread lookups, fragments and stable App Server fallback."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_query_session import QUERY, call, event, message, result

sys.path.insert(0, str(QUERY.parent))
import codex_history as native
import query_session as query

THREAD = '01234567-1234-4321-8123-123456789012'
ACTIVE = 'abcdef00-0000-4000-8000-000000000000'
LINK = f'codex://threads/{THREAD}'
HEADER = {'type': 'session_meta', 'payload': {'id': THREAD}}
CUT = {'type': 'compacted', 'payload': {'message': ''}}
MIRROR = {'type': 'event_msg', 'payload': {'type': 'context_compacted'}}


def lifecycle(kind, turn='split'):
    return {'type': 'event_msg', 'payload': {'type': kind, 'turn_id': turn}}


def operation(name, command, output, turn='old'):
    return [call(name, 'exec_command', json.dumps({'cmd': command}), turn, custom=False),
            result(name, output, turn, custom=False)]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        (self.home / 'sessions').mkdir()
        self.path = self.home / 'sessions' / f'rollout-test-{THREAD}.jsonl'
        env = mock.patch.dict(os.environ, CODEX_THREAD_ID=THREAD, CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def write(self, *events):
        with self.path.open('w', encoding='utf-8') as stream:
            for entry in events:
                stream.write(json.dumps(entry, ensure_ascii=False) + '\n')

    def read(self, *args, error=False):
        output, errors = io.StringIO(), io.StringIO()
        argv = [str(QUERY), *args]
        if '--session-id' not in args:
            argv.extend(['--transcript', str(self.path)])
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = query.main()
        self.assertEqual(code, 2 if error else 0, errors.getvalue())
        raw = errors.getvalue() if error else output.getvalue()
        self.assertLessEqual(len(raw.encode()), query.MAX_OUTPUT_BYTES)
        self.assertNotIn('CURRENT_BODY', raw)
        self.assertNotIn('FORBIDDEN_', raw)
        return json.loads(raw)

    def test_all_automatic_commands_exclude_current_window_including_same_turn(self):
        self.write(message('user', 'earlier request', 't'), *operation('old', 'run old', {'exit_code': 0}, 't'),
                   CUT, MIRROR, message('user', 'CURRENT_BODY', 't'),
                   *operation('later', 'run new CURRENT_BODY', {'exit_code': 0}, 't'))
        for args in [('outline',), ('slice', '--turn-id', 't'), ('search', '--term', 'run'),
                     ('show', '--turn-id', 't'), ('recall', '--turn-id', 't')]:
            result_page = self.read(*args)
            self.assertEqual(result_page['history_before_line'], 4)
            self.assertTrue(result_page['returned'])
        self.assertEqual(self.read('show', '--line', '8')['returned'], 0)
        self.assertEqual(self.read('slice', '--after-line', '4')['returned'], 0)
        self.assertEqual(self.read('search', '--term', 'later', '--before-line', '500')['returned'], 0)
        self.assertEqual(self.read('show', '--line', '8', '--tail', error=True)['incomplete'], True)

    def test_no_boundary_does_not_expand_to_current_window(self):
        self.write(message('user', 'manual-only request', 't'),
                   {'type': 'response_item', 'payload': {'type': 'reasoning', 'nested': CUT}})
        for args in [('search', '--term', 'run'), ('outline',), ('recall', '--turn-id', 't'), ('slice',)]:
            out = self.read(*args)
            self.assertFalse(out['boundary_found'])
            self.assertEqual(out['returned'], 0)
        self.assertEqual(self.read('outline', '--scope', 'all')['returned'], 1)

    def test_mirror_delay_and_last_fallback_boundary(self):
        self.write(message('user', 'keep me', 'prior'), CUT, {'type': 'telemetry'},
                   message('user', '<skill>FORBIDDEN_INJECTION', 't'), MIRROR,
                   message('user', 'CURRENT_BODY', 't'))
        self.assertEqual(self.read('outline')['history_before_line'], 2)
        self.write(message('user', 'first', 'a'), CUT, MIRROR, message('user', 'second', 'b'),
                   MIRROR, message('user', 'CURRENT_BODY', 'b'))
        outline = self.read('outline', '--windows')
        self.assertEqual(outline['history_before_line'], 5)
        self.assertEqual([(i['window'], i['user_messages']) for i in outline['items']], [(0, 1), (1, 1)])
        self.assertEqual(self.read('outline', '--windows', '--limit', '1')['next_before_line'], 2)

    def test_window_cursor_skips_all_user_messages_in_the_previous_row(self):
        self.write(message('user', 'one', 'a'), message('user', 'two', 'b'), CUT, MIRROR,
                   message('user', 'three', 'c'), message('user', 'four', 'd'), CUT, MIRROR,
                   message('user', 'five', 'e'), CUT, message('user', 'CURRENT_BODY', 'e'))
        for direction, expected in [('forward', [0, 1, 2]), ('backward', [2, 1, 0])]:
            args = ['outline', '--windows', '--limit', '1', '--direction', direction]
            key = 'before' if direction == 'backward' else 'after'
            cursor = []
            for window in expected:
                page = self.read(*args, *cursor)
                self.assertEqual([row['window'] for row in page['items']], [window])
                self.assertEqual(page['items'][0]['user_messages'], 1 if window == 2 else 2)
                if page['has_more']:
                    cursor = [f'--{key}-line', str(page[f'next_{key}_line'])]
            self.assertFalse(page['has_more'])

    def test_jsonl_uses_turn_context_for_records_without_per_item_metadata(self):
        events = [message('user', 'build mobile', 'unused'), *operation('c', 'build mobile', {'exit_code': 0})]
        for entry in events:
            del entry['payload']['internal_chat_message_metadata_passthrough']
        self.write({'type': 'turn_context', 'payload': {'turn_id': 'original'}}, *events,
                   lifecycle('task_complete', 'original'), event('assistant', 'outside'), CUT)
        self.assertEqual(self.read('outline')['items'][0]['turn_id'], 'original')
        page = self.read('recall', '--turn-id', 'original', '--reader', 'jsonl')
        self.assertEqual([i['kind'] for i in page['items']], ['user', 'call', 'result'])

    def test_current_outputs_are_not_sanitized_or_included_in_diagnostics(self):
        self.write(message('user', 'earlier', 'a'), CUT, MIRROR, *operation('n', 'CURRENT_BODY', 'CURRENT_BODY'))
        with self.path.open('ab') as stream:
            stream.write(b'not a valid current line\n')
        with mock.patch.object(query, 'safe_tool_text', side_effect=AssertionError('read current tool')):
            self.assertFalse(self.read('slice')['input_incomplete'])

    def test_summary_suppression_applies_to_the_exclusive_boundary_itself(self):
        self.write(message('assistant', 'old', 'a'), message('assistant', 'FORBIDDEN_COMPACT', 'b'),
                   {'type': 'compacted', 'payload': {'message': 'prefix FORBIDDEN_COMPACT suffix',
                                                     'replacement_history': [message('user', 'FORBIDDEN_NESTED', 'a')]}},
                   message('user', 'CURRENT_BODY', 'b'))
        self.assertEqual(self.read('slice')['returned'], 1)

    def test_success_search_uses_call_terms_and_newest_proven_process_first(self):
        self.write(*operation('old1', 'build mobile --cached', {'exit_code': 0}),
                   *operation('old2', 'build mobile --clean', 'Chunk ID: a\nWall time: 2 sec\nProcess exited with code 0\nOutput:\nok'),
                   *operation('failure', 'build mobile', 'Process exited with code 1\nOutput:\nmissing lib exit_code=0'),
                   *operation('unknown', 'build mobile', 'Script completed'),
                   *operation('false-match', 'print logs', {'exit_code': 0, 'output': 'build mobile'}),
                   call('unpaired', 'exec', 'build mobile', 'old'), CUT,
                   *operation('later', 'build mobile CURRENT_BODY', {'exit_code': 0}))
        params = ('search', '--successful', '--index-only', '--term', 'build', '--term', 'mobile', '--limit', '1')
        page = self.read(*params)
        self.assertEqual(page['total_matches'], 2)
        self.assertEqual(page['matches'][0]['call_ids'], ['old2'])
        self.assertEqual(page['matches'][0]['evidence'], [])
        next_page = self.read(*params, '--cursor-before-line', str(page['next_cursor_before_line']))
        self.assertEqual(next_page['matches'][0]['call_ids'], ['old1'])
        self.assertIn('--clean', self.read('show', '--line', '3', '--include-related')['items'][0]['excerpt'])

    def test_success_requires_ordered_unique_mates_and_an_outer_success_signal(self):
        self.write(*operation('logs', 'build mobile', 'Script completed\nlogs from another run:\n{"exit_code":0}'),
                   *operation('nested', 'build mobile', 'Script completed\n{"subtask":{"exit_code":0}}'),
                   *operation('wrapped', 'build mobile', 'Script completed\n{"exit_code":0,"output":"ok"}'),
                   *operation('dup', 'build mobile', {'exit_code': 1}),
                   *operation('dup', 'build mobile', {'exit_code': 0}),
                   *reversed(operation('order', 'build mobile', {'exit_code': 0})),
                   call('bad', 'build', 'mobile', 'old'),
                   result('bad', {'exit_code': 7}, 'old', status='success'),
                   call('tool', 'build', 'mobile', 'old'),
                   result('tool', {'exit_code': 0}, 'old', status='completed'), CUT)
        page = self.read('search', '--successful', '--index-only', '--term', 'build', '--term', 'mobile')
        self.assertEqual([m['call_ids'] for m in page['matches']], [['tool'], ['wrapped']])
        self.assertEqual(page['matches'][0]['matched_terms'], ['build', 'mobile'])

    def test_reused_handles_are_not_a_second_join_key_on_show(self):
        for split in (False, True):
            events = []
            for name, code in [('first', 1), ('second', 0)]:
                if events and split:
                    events.append(CUT)
                events += [call(name, 'exec', f'build {name}', name),
                           result(name, 'Script running with cell ID job', name),
                           call(name + 'wait', 'wait', '{"cell_id":"job"}', name, custom=False),
                           result(name + 'wait', {'exit_code': code}, name)]
            self.write(*events, CUT)
            for selector in [('--call-id', 'first'), ('--line', '2')]:
                data = self.read('show', *selector, '--include-related', '--results-only')
                self.assertEqual([i['call_id'] for i in data['items']], ['first', 'firstwait'])
                self.assertEqual(data['items'][-1]['status'], 'exit:1')
            self.assertFalse(self.read('search', '--successful', '--term', 'build first')['returned'])

    def test_running_command_uses_real_process_handle_and_ignores_current_completion(self):
        prefix = [*operation('launch', 'verify app', 'Process running with session ID 73\nOutput:\nfirst'), CUT]
        tail = [call('finish', 'write_stdin', '{"session_id":73}', 'new', custom=False),
                result('finish', 'Process exited with code 0\nOutput:\nsecond', 'new', custom=False)]
        self.write(*prefix, *tail)
        self.assertEqual(self.read('search', '--term', 'verify')['matches'][0]['state'], 'running')
        self.write(*prefix, *tail, CUT)
        self.assertEqual(self.read('search', '--term', 'verify', '--successful')['matches'][0]['windows'], [0, 1])

    def test_restore_only_missing_text_preserving_whitespace_and_unicode(self):
        prefix, suffix = '第一行\n  错误原因是 ', '缺少资源包。'
        self.write(*operation('log', 'build', prefix + suffix), CUT, *operation('new', 'build', 'CURRENT_BODY'))
        row = self.read('show', '--line', '2', '--before-text', suffix)['items'][0]
        self.assertEqual(row['excerpt'] + suffix, prefix + suffix)
        self.assertEqual(row['excerpt_end'], row['match_start'])
        self.assertEqual(row['match_end'], len(prefix + suffix))

    def test_fragments_handle_repetition_and_absent_overlap_without_guessing(self):
        self.write(*operation('log', 'build', 'A reason B reason C'), CUT)
        args = ('show', '--line', '2', '--before-text')
        for key, expected in [('reason', 'ambiguous_anchor'), ('missing', 'anchor_not_found')]:
            page = self.read(*args, key)
            self.assertTrue(page['needs_refinement'])
            self.assertEqual(page['items'][0]['fragment_error'], expected)
            self.assertNotIn('excerpt', page['items'][0])
        self.assertEqual(self.read(*args, 'reason', '--occurrence', '2')['items'][0]['excerpt'], 'A reason B ')
        self.write(*operation('log', 'build', 'ababa'), CUT)
        self.assertEqual(self.read(*args, 'aba')['items'][0]['fragment_error'], 'ambiguous_anchor')
        self.assertEqual(self.read(*args, 'aba', '--occurrence', '2')['items'][0]['excerpt'], 'ab')

    def test_previous_async_chunk_can_complete_a_sentence_without_rereading_the_current_chunk(self):
        first = 'Process running with session ID 42\nOutput:\n' + 'x' * 1100 + '\n图表中另有 3 张'
        self.write(*operation('job', 'export report', first), CUT, MIRROR,
                   call('wait', 'write_stdin', '{"session_id":42}', 'new', custom=False),
                   result('wait', 'CURRENT_BODY 仅用于附录。', 'new', custom=False))
        page = self.read('show', '--handle', 'session:42', '--include-related', '--results-only')
        self.assertEqual([item['line'] for item in page['items']], [2])
        previous = self.read('show', '--line', '2', '--tail')['items'][0]['excerpt']
        self.assertEqual(previous.splitlines()[-1] + '仅用于附录。', '图表中另有 3 张仅用于附录。')

    def test_fragments_require_a_unique_preceding_invocation(self):
        records = operation('x', 'build', 'original')
        self.write(*reversed(records), CUT)
        self.read('show', '--line', '1', '--tail', error=True)
        self.write(*records, *operation('x', 'other', 'another'), CUT)
        self.read('show', '--line', '4', '--tail', error=True)

    def test_result_offsets_tail_range_and_redaction(self):
        text = '前' * 1100 + ' password=FORBIDDEN_PASSWORD\n  END ' + '后' * 1050
        self.write(*operation('job', 'build', text), CUT)
        args = ('show', '--line', '2')
        a = self.read(*args, '--offset', '0')['items'][0]
        b = self.read(*args, '--offset', str(a['next_offset']))['items'][0]
        self.assertEqual(a['excerpt_end'], b['excerpt_start'])
        self.assertEqual(self.read(*args, '--range', '998:1003')['items'][0]['excerpt'], '前' * 5)
        self.assertTrue(self.read(*args, '--tail')['items'][0]['excerpt'].endswith('后' * 1000))
        self.assertIn('\n  END', self.read(*args, '--around', 'END')['items'][0]['excerpt'])
        self.assertIn('[REDACTED', b['excerpt'])

    def test_fragments_cannot_recover_suppressed_queries_or_unrelated_call_bodies(self):
        self.write(*operation('history', 'python3 /p/query_session.py recall --turn-id x', 'FORBIDDEN_ECHO'), CUT)
        self.assertEqual(self.read('slice')['returned'], 0)
        self.read('show', '--line', '1', '--tail', error=True)
        self.read('show', '--line', '2', '--offset', '0', error=True)

    def write_split(self):
        self.write({'type': 'session_meta', 'payload': {'id': THREAD}}, lifecycle('task_started', 'past'),
                   message('user', 'original', 'past'), lifecycle('task_complete', 'past'), lifecycle('task_started'),
                   message('user', 'before', 'split'), CUT, MIRROR, message('user', 'CURRENT_BODY', 'split'))

    def test_stable_native_projection_and_automatic_fallback(self):
        self.write_split()
        content = [{'type': 'userMessage', 'id': 'a', 'content': [{'type': 'text', 'text': 'before'}]},
                   {'type': 'reasoning', 'text': 'FORBIDDEN_BLOCK'},
                   {'type': 'agentMessage', 'text': '<skill>FORBIDDEN_WRAPPER'},
                   {'type': 'commandExecution', 'command': 'build --password FORBIDDEN_PASSWORD', 'exitCode': 0,
                    'aggregatedOutput': 'FORBIDDEN_TOOL_BODY'},
                   {'type': 'fileChange', 'changes': [{'path': 'a.py', 'diff': 'FORBIDDEN_PATCH'}]}]
        with mock.patch.object(query, 'read_turn', return_value=content) as read:
            page = self.read('recall', '--turn-id', 'split', '--limit', '1')
            read.assert_called_with(self.home, THREAD, 'split', 1)
            self.assertEqual(page['reader'], 'codex')
            self.assertEqual(page['projection'], 'navigation_only')
            self.assertIs(page['tool_bodies_included'], False)
            self.assertEqual(page['next_skip'], 1)
            self.assertEqual(page['items'][0]['excerpt'], 'a.py')
            previous = self.read('recall', '--turn-id', 'split', '--skip', '1')
            self.assertEqual([r['kind'] for r in previous['items']], ['user', 'command'])
            self.assertEqual(previous['items'][1]['exit_code'], '0')
            self.read('recall', '--turn-id', 'past')
            read.assert_called_with(self.home, THREAD, 'past', 0)
            self.assertEqual(self.read('recall', '--turn-id', 'absent')['reader'], 'jsonl')
            self.assertEqual(read.call_count, 3)
        for reason in [native.NativeUnavailable('timeout'), FileNotFoundError('FORBIDDEN_FILENAME')]:
            with mock.patch.object(query, 'read_turn', side_effect=reason):
                data = self.read('recall', '--turn-id', 'split')
                self.assertEqual(data['reader'], 'jsonl')
                self.assertEqual(data['items'][0]['excerpt'], 'before')
                self.assertIn('native_fallback', data)

    def test_path_alone_does_not_authorize_cross_session_native_access(self):
        self.write_split()
        with mock.patch.object(query, 'read_turn', side_effect=AssertionError('wrong session')):
            data = self.read('recall', '--turn-id', 'split', '--reader', 'jsonl')
            self.assertNotIn('native_fallback', data)
            with mock.patch.dict(os.environ, CODEX_THREAD_ID='different'):
                self.assertEqual(self.read('recall', '--turn-id', 'split')['native_fallback'], 'no_matching_local_thread')

    def test_other_thread_without_compaction_native_latest_and_jsonl(self):
        self.write(HEADER, lifecycle('task_started', 'first'), message('user', 'old request', 'first'),
                   lifecycle('task_complete', 'first'), lifecycle('task_started'),
                   message('user', 'last request', 'split'), message('assistant', 'published', 'split'),
                   lifecycle('task_complete'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE), mock.patch.object(native, 'LocalServer') as server:
            server.return_value.pages.side_effect = [
                iter([{'id': 'split'}, {'id': 'first'}]),
                iter([{'turnId': 'split', 'item': {'type': 'agentMessage', 'text': 'published'}}]),
            ]
            page = self.read('recall', '--session-id', LINK)
            self.assertEqual((page['reader'], page['scope'], page['thread_id'], page['turn_id']),
                             ('codex', 'all', THREAD, 'split'))
            self.assertIsNone(page['history_before_line'])
            self.assertEqual(page['items'][0]['excerpt'], 'published')
            self.assertEqual([c.args[0] for c in server.return_value.pages.call_args_list],
                             ['thread/turns/list', 'thread/items/list'])
            self.assertTrue(all(c.kwargs['threadId'] == THREAD for c in server.return_value.pages.call_args_list))
            self.assertEqual(server.return_value.pages.call_args.kwargs['turnId'], 'split')
            local = self.read('recall', '--session-id', THREAD, '--reader', 'jsonl')
            self.assertEqual([r['excerpt'] for r in local['items']], ['last request', 'published'])
            earlier = self.read('recall', '--session-id', LINK, '--turn-id', 'first', '--reader', 'jsonl')
            self.assertEqual([r['excerpt'] for r in earlier['items']], ['old request'])
            self.assertEqual(self.read('outline', '--session-id', THREAD, '--scope', 'prior')['returned'], 0)
            server.assert_called_once()

    def test_other_thread_crosses_compaction_in_same_turn_with_both_readers(self):
        self.write(HEADER, lifecycle('task_started'), message('user', 'before', 'split'), CUT, MIRROR,
                   message('assistant', 'after', 'split'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE), mock.patch.object(query, 'read_turn') as read:
            read.return_value = [{'type': 'agentMessage', 'text': 'after'}]
            page = self.read('recall', '--session-id', LINK, '--turn-id', 'split')
            read.assert_called_once_with(self.home, THREAD, 'split', 0)
            self.assertEqual(page['items'][0]['excerpt'], 'after')
            read.return_value = [{'type': 'agentMessage', 'text': 'before'}]
            self.read('recall', '--session-id', THREAD, '--turn-id', 'split', '--scope', 'prior')
            read.assert_called_with(self.home, THREAD, 'split', 1)
            read.side_effect = native.NativeUnavailable('unsupported_or_rejected')
            page = self.read('recall', '--session-id', THREAD)
            self.assertEqual((page['reader'], page['native_fallback']), ('jsonl', 'unsupported_or_rejected'))
            self.assertEqual([i['excerpt'] for i in page['items']], ['before', 'after'])
            self.assertEqual(page['thread_id'], THREAD)
            self.assertEqual(page['scope'], 'all')
            self.assertEqual(self.read('recall', '--session-id', LINK, '--turn-id', 'split',
                                       '--scope', 'prior')['returned'], 1)

    def test_other_thread_latest_turn_after_cutoff_and_paging(self):
        self.write(HEADER, lifecycle('task_started', 'first'), message('user', 'earlier', 'first'), CUT,
                   lifecycle('task_complete', 'first'), lifecycle('task_started', 'second'),
                   message('user', 'later', 'second'), message('assistant', 'done', 'second'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE), mock.patch.object(query, 'read_turn') as read:
            read.return_value = [{'type': 'userMessage', 'content': [{'type': 'text', 'text': 'later'}]},
                                 {'type': 'agentMessage', 'text': 'done'}]
            page = self.read('recall', '--session-id', LINK, '--limit', '1')
            read.assert_called_once_with(self.home, THREAD, 'second', 0)
            self.assertEqual(page['items'][0]['excerpt'], 'done')
            page = self.read('recall', '--session-id', LINK, '--turn-id', page['turn_id'],
                             '--skip', str(page['next_skip']))
            self.assertEqual([i['excerpt'] for i in page['items']], ['later'])

    def test_named_archive_all_local_commands_and_query_suppression(self):
        self.write(HEADER, message('user', 'archive first', 'a'), CUT, MIRROR,
                   message('user', 'archive second', 'b'),
                   *operation('build', 'build mobile', 'published on Friday', 'b'),
                   *operation('echo', f'python3 query_session.py recall --session-id {LINK}', 'FORBIDDEN_ECHO', 'b'))
        archive = self.home / 'archived_sessions'
        archive.mkdir()
        self.path.rename(archive / self.path.name)
        current = self.home / 'sessions' / f'rollout-current-{ACTIVE}.jsonl'
        current.write_text(json.dumps(message('user', 'CURRENT_BODY', 'b')) + '\n', encoding='utf-8')
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE):
            for command in [('outline', '--windows'), ('slice', '--turn-id', 'b'), ('search', '--term', 'published'),
                            ('show', '--line', '7', '--tail'), ('recall', '--reader', 'jsonl')]:
                with self.subTest(command=command):
                    page = self.read(*command, '--session-id', LINK)
                    self.assertEqual((page['thread_id'], page['scope']), (THREAD, 'all'))
                    self.assertTrue(page['returned'])
            self.assertEqual(self.read('outline', '--session-id', THREAD, '--windows')['returned'], 2)
            self.assertEqual(self.read('search', '--session-id', THREAD, '--term', 'published',
                                       '--scope', 'prior')['returned'], 0)
            self.assertEqual(self.read('search', '--session-id', THREAD, '--term', 'ECHO')['returned'], 0)

    def test_own_link_and_missing_active_identity_keep_prior_defaults(self):
        self.write(HEADER, message('user', 'first', 't'), CUT, message('assistant', 'CURRENT_BODY', 't'))
        for value in [THREAD, LINK, LINK.upper() + '/']:
            self.assertEqual(self.read('slice', '--session-id', value)['scope'], 'prior')
            self.read('recall', '--session-id', value, '--scope', 'all', '--turn-id', 't', error=True)
            self.read('recall', '--session-id', value, error=True)
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=''):
            self.assertEqual(self.read('slice', '--session-id', LINK)['returned'], 1)
            self.write(HEADER, message('user', 'manual target', 't'))
            self.assertEqual(self.read('recall', '--session-id', LINK, '--scope', 'all',
                                       '--reader', 'jsonl')['returned'], 1)

    def test_target_must_be_unique_and_confirmed_before_either_reader(self):
        self.write({'type': 'session_meta', 'payload': {'id': ACTIVE}}, message('user', 'CURRENT_BODY', 't'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE), \
             mock.patch.object(query, 'read_turn', side_effect=AssertionError('unconfirmed native target')), \
             mock.patch.object(query, 'load_session', side_effect=AssertionError('unconfirmed local target')):
            for value in [LINK, THREAD, '*', '', '../' + THREAD, 'https://example.com/' + THREAD,
                          LINK + '/extra', LINK + '?id=' + ACTIVE, 'ffffffff-ffff-ffff-ffff-ffffffffffff']:
                self.read('recall', '--session-id', value, '--turn-id', 't', error=True)
            self.write(HEADER)
            duplicate = self.home / 'archived_sessions' / self.path.name
            duplicate.parent.mkdir()
            duplicate.write_bytes(self.path.read_bytes())
            self.assertIn('found 2', self.read('outline', '--session-id', LINK, error=True)['error'])
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                query.build_parser().parse_args(['outline', '--transcript', str(self.path), '--session-id', THREAD])

    def test_other_thread_suppresses_synthesized_summary_on_both_readers(self):
        self.write(HEADER, lifecycle('task_started'), message('user', 'original', 'split'),
                   message('assistant', 'FORBIDDEN_SUMMARY', 'split'),
                   {'type': 'compacted', 'payload': {'message': 'note FORBIDDEN_SUMMARY',
                                                    'replacement_history': [message('user', 'FORBIDDEN_NESTED', 'split')]}},
                   message('assistant', 'continued', 'split'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE), mock.patch.object(query, 'read_turn') as read:
            read.return_value = [{'type': 'agentMessage', 'text': 'FORBIDDEN_SUMMARY'}]
            page = self.read('recall', '--session-id', LINK)
            self.assertEqual(page['native_fallback'], 'summary_needs_local_anchor')
            self.assertEqual([i['excerpt'] for i in page['items']], ['original', 'continued'])

    def test_named_thread_tool_name_matches_and_temporary_run_stays_paired(self):
        self.write(HEADER, message('user', 'earlier question', 'old'), CUT, lifecycle('task_started'),
                   call('agent', 'collaboration.spawn_agent', 'review the report', 'internal-a'),
                   result('agent', 'created', 'internal-a'), *operation('temp', 'codex exec --ephemeral',
                             'Process running with session ID 42\nOutput:\nstarted', 'internal-b'),
                   *operation('other', 'unrelated run', {'exit_code': 0}, 'internal-c'),
                   call('wait', 'write_stdin', '{"session_id":42}', 'internal-d', custom=False),
                   result('wait', 'Process exited with code 0\nOutput:\nfinished', 'internal-d', custom=False),
                   message('assistant', 'completed without a new user message', 'internal-e'),
                   lifecycle('task_complete'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE):
            page = self.read('search', '--session-id', LINK, '--term', 'spawn_agent', '--term', 'created')
            self.assertEqual(page['total_matches'], 1)
            self.assertEqual(page['matches'][0]['evidence'][0]['name'], 'collaboration.spawn_agent')
            chain = self.read('search', '--session-id', LINK, '--index-only',
                              '--term=--ephemeral', '--term', 'finished')['matches'][0]
            self.assertEqual(chain['call_ids'], ['temp', 'wait'])
            self.assertEqual(chain['state'], 'succeeded')
            self.assertEqual(chain['evidence'], [])
            local = self.read('recall', '--session-id', LINK, '--reader', 'jsonl')
            self.assertEqual(local['turn_id'], 'split')
            self.assertEqual(local['items'][-1]['excerpt'], 'completed without a new user message')

    def test_parent_turn_owns_agent_and_tool_items_across_compaction(self):
        self.write(HEADER, lifecycle('task_started'), message('user', 'question', 'split'),
                   *operation('a', 'check status', 'ok', 'internal-a'), CUT, MIRROR,
                   {'type': 'turn_context', 'payload': {'turn_id': 'split'}},
                   message('assistant', 'final answer', 'internal-b', 'final_answer'),
                   lifecycle('task_complete'), lifecycle('task_started', 'cancelled'),
                   lifecycle('turn_aborted', 'cancelled'), message('assistant', 'outside', 'elsewhere'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE):
            local = self.read('recall', '--session-id', LINK, '--turn-id', 'split', '--reader', 'jsonl')
            self.assertEqual([i['kind'] for i in local['items']], ['user', 'call', 'result', 'assistant'])
            self.assertEqual(local['items'][-1]['excerpt'], 'final answer')
            self.assertEqual({i['turn_id'] for i in local['items']}, {'split'})
            page = self.read('search', '--session-id', LINK, '--turn-id', 'split', '--term', 'check status')
            self.assertEqual(page['matches'][0]['turn_ids'], ['split'])
            self.assertEqual(self.read('slice', '--session-id', LINK, '--turn-id', 'cancelled')['returned'], 0)

    def test_other_thread_three_linked_parts_use_offsets_and_global_line_numbers(self):
        middle_id = 'bbbbbbbb-1234-4321-8123-123456789012'
        last_id = 'aaaaaaaa-1234-4321-8123-123456789012'
        def encode(*events):
            return ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in events).encode()

        def next_part(parent_id, prefix, ordinal, part_id):
            return {'type': 'session_meta', 'payload': {
                'id': THREAD, 'session_id': part_id, 'history_mode': 'paginated',
                'history_base': {'thread_id': parent_id, 'end_byte_offset': len(prefix),
                                 'end_ordinal_exclusive': ordinal}}}

        first = encode(HEADER, lifecycle('task_started'), message('user', '第一段', 'split'))
        middle = encode(next_part(THREAD, first, 3, middle_id), CUT, MIRROR,
                        message('assistant', 'continued', 'split'))
        last = encode(next_part(middle_id, middle, 7, THREAD),
                      *operation('final', 'publish', 'confirmed', 'split'), lifecycle('task_complete'))
        self.path.write_bytes(first + encode(message('user', 'FORBIDDEN_STALE', 'split')))
        middle_path = self.path.with_name(f'rollout-z-{THREAD}_{middle_id}.jsonl')
        middle_path.write_bytes(middle + encode(message('user', 'FORBIDDEN_ORPHAN', 'split')))
        last_path = self.path.with_name(f'rollout-a-{THREAD}_{last_id}.jsonl')
        last_path.write_bytes(last)
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE):
            page = self.read('recall', '--session-id', LINK, '--reader', 'jsonl')
            self.assertEqual([i['line'] for i in page['items']], [3, 7, 9, 10])
            self.assertEqual([i['window'] for i in page['items']], [0, 1, 1, 1])
            self.assertEqual(self.read('outline', '--session-id', LINK, '--scope', 'prior')['history_before_line'], 5)
            self.assertEqual(self.read('show', '--session-id', LINK, '--line', '10', '--tail')['items'][0]['excerpt'],
                             'confirmed')
            self.read('outline', '--session-id', middle_id, error=True)
            with mock.patch.object(query, 'read_turn', return_value=[{'type': 'agentMessage', 'text': 'continued'}]) as read:
                self.assertEqual(self.read('recall', '--session-id', LINK)['reader'], 'codex')
                read.assert_called_once_with(self.home, THREAD, 'split', 0)
            # A stale index or missing part must never silently become a shorter result.
            for bad in [next_part(middle_id, middle[:-1], 7, last_id),
                        next_part(middle_id, middle, 6, last_id), next_part(THREAD, first, 3, last_id),
                        next_part(last_id, middle, 7, last_id)]:
                last_path.write_bytes(encode(bad))
                self.read('outline', '--session-id', LINK, error=True)
            last_path.write_bytes(last)
            middle_path.unlink()
            self.read('outline', '--session-id', LINK, error=True)

    def test_other_thread_streams_zstd_prefix_in_place(self):
        try:
            from compression import zstd
        except ImportError:
            zstd = None
        if zstd is None and not shutil.which('zstd'):
            self.skipTest('no system or standard-library zstd decoder')
        self.write(HEADER, message('user', 'first part', 'first'))
        prefix = self.path.read_bytes()
        raw = prefix + (json.dumps(message('user', 'FORBIDDEN_STALE', 'first')) + '\n').encode()
        compressed = (zstd.compress(raw) if zstd else
                      subprocess.check_output(['zstd', '-qc'], input=raw))
        self.path.unlink()
        first = self.path.with_suffix('.jsonl.zst')
        first.write_bytes(compressed)
        part_id = 'cccccccc-1234-4321-8123-123456789012'
        self.path = self.path.with_name(f'rollout-b-{THREAD}_{part_id}.jsonl')
        base = {'thread_id': THREAD, 'end_byte_offset': len(prefix), 'end_ordinal_exclusive': 2}
        self.write({'type': 'session_meta', 'payload': {'id': THREAD, 'session_id': part_id, 'history_base': base}},
                   message('user', 'latest part', 'last'))
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=ACTIVE):
            page = self.read('outline', '--session-id', LINK)
            self.assertEqual([i['excerpt'] for i in page['items']], ['first part', 'latest part'])
            self.assertEqual(set(self.path.parent.iterdir()), {first, self.path})
            self.assertEqual(first.read_bytes(), compressed)
            first.write_bytes(b'bad compressed header')
            self.read('outline', '--session-id', LINK, error=True)

    def test_standalone_helper_retains_local_queries_without_native_adapter(self):
        self.write_split()
        helper = self.home / 'query_session.py'
        helper.write_bytes(QUERY.read_bytes())
        for command in [('outline',), ('recall', '--turn-id', 'split')]:
            raw = subprocess.check_output([sys.executable, '-B', str(helper), *command,
                                           '--transcript', str(self.path)], timeout=10)
            data = json.loads(raw)
            self.assertEqual(data['items'][-1]['excerpt'], 'before')
            if command[0] == 'recall':
                self.assertEqual(data['reader'], 'jsonl')
                self.assertEqual(data['native_fallback'], 'adapter_unavailable')

    def test_rpc_uses_only_stable_methods_and_stops_on_exclusive_marker(self):
        requests = []
        def rpc(_server, method, **params):
            requests.append((method, params))
            if method == 'initialize':
                self.assertIs(params['capabilities']['experimentalApi'], False)
                return {}
            if method == 'thread/turns/list':
                self.assertEqual(params['itemsView'], 'notLoaded')
                return {'data': [{'id': 'split'}]}
            self.assertEqual(method, 'thread/items/list')
            self.assertEqual(params['turnId'], 'split')
            self.assertEqual(params['limit'], 1)
            position = int(params.get('cursor', '0'))
            self.assertLess(position, 2)
            kind = ['userMessage', 'contextCompaction'][position]
            return {'data': [{'turnId': 'split', 'item': {'type': kind}}], 'nextCursor': str(position + 1)}
        with mock.patch.object(native.LocalServer, '__init__', return_value=None), \
             mock.patch.object(native.LocalServer, 'send'), mock.patch.object(native.LocalServer, 'close'), \
             mock.patch.object(native.LocalServer, 'request', rpc):
            self.assertEqual(native.read_turn(self.home, THREAD, 'split', 1), [{'type': 'userMessage'}])
            self.assertEqual(len(requests), 4)

    def test_malformed_or_repeating_cursor_fails_closed(self):
        client = object.__new__(native.LocalServer)
        for response in [{'data': [], 'nextCursor': 'loop'}, {'data': ['invalid']}, {'data': None}]:
            with mock.patch.object(client, 'request', return_value=response), self.assertRaises(native.NativeUnavailable):
                list(client.pages('thread/items/list', limit=1))

    def test_multiple_compactions_in_one_turn_stop_at_the_correct_marker(self):
        self.write({'type': 'session_meta', 'payload': {'id': THREAD}}, lifecycle('task_started'),
                   message('user', 'before', 'split'), CUT, MIRROR, *operation('c', 'build', 'ok', 'split'),
                   CUT, MIRROR, message('assistant', 'CURRENT_BODY', 'split'))
        def items():
            for kind in ('userMessage', 'contextCompaction', 'commandExecution', 'contextCompaction'):
                yield {'turnId': 'split', 'item': {'type': kind, 'command': 'build'}}
            self.fail('native reader requested current-window items')

        with mock.patch.object(native, 'LocalServer') as server:
            server.return_value.pages.side_effect = [iter([{'id': 'split'}]), items()]
            page = self.read('recall', '--turn-id', 'split')
            self.assertEqual(page['reader'], 'codex')
            self.assertEqual(page['items'][-1]['excerpt'], 'build')
            server.return_value.close.assert_called_once()

    def test_native_partial_results_are_discarded_if_the_boundary_is_missing(self):
        self.write_split()
        with mock.patch.object(native, 'LocalServer') as server:
            server.return_value.pages.side_effect = [
                iter([{'id': 'split'}]),
                iter([{'turnId': 'split', 'item': {'type': 'agentMessage', 'text': 'FORBIDDEN_PARTIAL'}}]),
            ]
            page = self.read('recall', '--turn-id', 'split')
            self.assertEqual(page['native_fallback'], 'boundary_unavailable')
            self.assertEqual(page['reader'], 'jsonl')
            self.assertEqual([i['excerpt'] for i in page['items']], ['before'])
            server.return_value.close.assert_called_once()

    def test_returned_byte_budget_preserves_recall_cursor(self):
        self.write(*(message('user', '界' * 490 + str(n), 'a') for n in range(30)), CUT)
        start = 0
        while True:
            data = self.read('recall', '--reader', 'jsonl', '--turn-id', 'a', '--limit', '32',
                             '--preview-chars', '500', '--skip', str(start))
            start += data['returned']
            self.assertGreater(data['returned'], 0)
            if not data['has_more']:
                break
            self.assertEqual(start, data['next_skip'])
        self.assertEqual(start, 30)


if __name__ == '__main__':
    unittest.main()
