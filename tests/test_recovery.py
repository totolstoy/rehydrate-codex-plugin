"""0.5.0 defaults, prior-only evidence, fragments and stable App Server fallback."""

import contextlib
import io
import json
import os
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
        argv = [str(QUERY), *args, '--transcript', str(self.path)]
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

    def test_cross_session_native_access_and_explicit_jsonl(self):
        self.write_split()
        with mock.patch.object(query, 'read_turn', side_effect=AssertionError('wrong session')):
            data = self.read('recall', '--turn-id', 'split', '--reader', 'jsonl')
            self.assertNotIn('native_fallback', data)
            with mock.patch.dict(os.environ, CODEX_THREAD_ID='different'):
                self.assertEqual(self.read('recall', '--turn-id', 'split')['native_fallback'], 'no_matching_local_thread')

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
