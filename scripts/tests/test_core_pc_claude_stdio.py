"""Operational bridge fixtures; no native CLI, credentials or live handoff."""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import pc_claude_stdio as bridge
from relay_core.identity import Denied

SESSION = '98b493a3-a1a4-4ef2-b7da-b9bf48ece0fe'
WORKSPACE = str(bridge.WORKSPACE_ROOT / 'duts')


class PcClaudeStdioTests(unittest.TestCase):
    def test_2321_bookkeeping_never_closes_work_or_crosses_scope(self):
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        pending = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'pending'}]}}
        for kind in ('session-owner', 'tools-used', 'api-request-shape', 'api-request-blob', 'api-request'):
            bridge.quiescent_history(self.history(final, {'type': kind}), SESSION, WORKSPACE)
            with self.assertRaises(Denied):
                bridge.quiescent_history(self.history(pending, final, {'type': kind}), SESSION, WORKSPACE)
            with self.assertRaises(Denied):
                bridge.quiescent_history(self.history(final, {'type': kind, 'sessionId': 'foreign'}), SESSION, WORKSPACE)
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(final, {'type': 'future-unknown'}), SESSION, WORKSPACE)

    def test_reviewed_fable_runtime_pin(self):
        expected = '426c33815ca6645a772f722fbff10dbf2cbdb124a8aeab733c1365dbf8bbf61f'
        self.assertEqual(bridge.BINARY_SHA256, expected)
        self.assertEqual(bridge.BINARY, bridge.OWNER / '.local/share/pc-migration-native/claude-2.1.321/claude')

    def history(self, *rows):
        return io.BytesIO(b''.join(json.dumps({'sessionId': SESSION, 'cwd': WORKSPACE, **row}).encode() + b'\n' for row in rows))

    def test_reviewed_monitor_orphan_summary_is_not_new_unfinished_shell_work(self):
        use = {'type': 'assistant', 'uuid': 'assistant-monitor', 'message': {'role': 'assistant', 'content':
            [{'type': 'tool_use', 'name': 'Monitor', 'id': 'monitor-tool'}]}}
        result = {'type': 'user', 'sourceToolAssistantUUID': 'assistant-monitor', 'toolUseResult':
            {'taskId': 'old-monitor', 'persistent': False, 'timeoutMs': 1800000},
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'monitor-tool'}]}}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        text = '<task-notification>\n<task-id>old-monitor</task-id>\n<task-id>__orphan_summary__:shell</task-id>\n<status>stopped</status>\n<summary>Native resume diagnostic</summary>\n<note>Old timers are marked stopped.</note>\n</task-notification>'
        note = {'type': 'user', 'origin': {'kind': 'task-notification'}, 'message': {'role': 'user', 'content': text}}
        def checked(prefix, *tail):
            body = self.history(*prefix).getvalue()
            review = {'path': '/reviewed', 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
            return bridge.quiescent_since_checkpoint(io.BytesIO(body + self.history(*tail).getvalue()), SESSION, WORKSPACE, review)
        checked([use, result, final], note)
        checked([{**use, 'cwd': WORKSPACE+'/build/worktree'}, {**result, 'cwd': WORKSPACE+'/build/worktree'}, final], note)
        for bad in [text.replace('old-monitor', 'unknown-task'), text.replace('stopped', 'running'),
                    text.replace('__orphan_summary__:shell', '__orphan_summary__:agent'), text + '\nextra user work']:
            with self.subTest(bad=bad), self.assertRaises(Denied):
                checked([use, result, final], {**note, 'message': {'role': 'user', 'content': bad}})
        for prefix in [[final], [{**use, 'isSidechain': True}, result, final],
                       [{**use, 'cwd': WORKSPACE+'-other'}, result, final],
                       [use, {**result, 'sourceToolAssistantUUID': 'other'}, final],
                       [use, {**result, 'toolUseResult': {**result['toolUseResult'], 'persistent': True}}, final],
                       [{**use, 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash', 'id': 'monitor-tool'}]}}, result, final]]:
            with self.subTest(prefix=prefix), self.assertRaises(Denied): checked(prefix, note)
        for pending in [{'type': 'queue-operation', 'operation': 'enqueue'},
                        {'type': 'user', 'message': {'role': 'user', 'content': 'new work'}},
                        {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'pending'}]}},
                        result]:
            with self.subTest(pending=pending), self.assertRaises(Denied): checked([use, result, final], pending, note)
        with self.assertRaises(Denied): bridge.quiescent_history(self.history(use, result, final, note), SESSION, WORKSPACE)

    def test_live_maintenance_check_is_read_only_not_a_recovery_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            owner = Path(folder)/'owner'; history = owner/'.claude/projects'/WORKSPACE.replace('/', '-').replace('.', '-')/(SESSION+'.jsonl')
            history.parent.mkdir(parents=True)
            body = self.history({'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}).getvalue()
            history.write_bytes(body)
            checkpoint = '/mnt/c/ProgramData/OracovaNativeRemote/claude-connector-'+'a'*32+'/handoff-'+SESSION+'.json'
            value = {'schema': 'ccrelay.personal_claude_handoff.v1', 'session_id': SESSION, 'workspace': WORKSPACE,
                     'source_writer': 'quiesced', 'uncertain_actions': [], 'profile': str(owner/'.claude'),
                     'history': {'path': str(history), 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}}
            original = Path.lstat
            original_fstat = os.fstat
            def owner_stat(result):
                fields = {k: getattr(result, k) for k in ('st_dev', 'st_ino', 'st_gid', 'st_nlink',
                                                          'st_size', 'st_mtime_ns', 'st_ctime_ns')}
                return SimpleNamespace(**fields, st_mode=result.st_mode & ~0o022, st_uid=1000)
            def metadata(path):
                result = original(path)
                if path == owner or owner in path.parents: return owner_stat(result)
                return SimpleNamespace(st_mode=result.st_mode & ~0o022, st_uid=0)
            with mock.patch.object(bridge, 'OWNER', owner), mock.patch.object(bridge, 'require_owner'), \
                    mock.patch.object(bridge, 'attest_workspaces', return_value=lambda:None), \
                    mock.patch.object(bridge, 'read_pinned', return_value=(None,value)), \
                    mock.patch.object(bridge, 'validate_handoff'), mock.patch.object(Path, 'lstat', metadata), \
                    mock.patch.object(os, 'fstat', side_effect=lambda fd: owner_stat(original_fstat(fd))), \
                    mock.patch.object(bridge, 'acquire_lease') as lease, mock.patch.object(bridge, 'no_session_writer') as writer, \
                    mock.patch.object(bridge.subprocess, 'Popen') as launch, mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                bridge.snapshot(WORKSPACE,SESSION,checkpoint,'a'*64,maintenance=True)
                frame=json.loads(out.getvalue())
                self.assertEqual(frame['type'],'ccrelay_claude_maintenance');self.assertTrue(frame['history_quiescent'])
                self.assertTrue(frame['read_only']);self.assertNotIn('source_writer',frame);self.assertNotIn('history',frame)
                history.write_bytes(body+self.history({'type':'user','message':{'role':'user','content':'unfinished'}}).getvalue())
                with self.assertRaises(Denied):bridge.snapshot(WORKSPACE,SESSION,checkpoint,'a'*64,maintenance=True)
                lease.assert_not_called();writer.assert_not_called();launch.assert_not_called()

    def test_reviewed_background_stop_is_diagnostic_not_a_new_task_receipt(self):
        use = {'type': 'assistant', 'uuid': 'assistant-bg', 'message': {'role': 'assistant', 'content':
            [{'type': 'tool_use', 'name': 'Bash', 'id': 'bg-tool'}]}}
        result = {'type': 'user', 'sourceToolAssistantUUID': 'assistant-bg',
            'toolUseResult': {'backgroundTaskId': 'old-bg'}, 'message': {'role': 'user', 'content':
            [{'type': 'tool_result', 'tool_use_id': 'bg-tool',
              'content': 'Command running in background with ID: old-bg. Output is being written.'}]}}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        text = ('<task-notification>\n<task-id>old-bg</task-id>\n<tool-use-id>bg-tool</tool-use-id>\n'
            '<status>stopped</status>\n<summary>Background shell command didn\'t finish before the previous session ended</summary>\n'
            '<note>No completion record was found for it in the previous session. It may have been stopped '
            '(via the UI, Monitor timeout, or agent teardown — these leave no transcript marker), or it may have '
            'been running when the previous Claude Code process exited. Check the output file for partial '
            'results before assuming it completed.</note>\n</task-notification>')
        note = {'type': 'user', 'origin': {'kind': 'task-notification'},
                'message': {'role': 'user', 'content': text}}
        def checked(prefix, *tail):
            body = self.history(*prefix).getvalue()
            review = {'path': '/reviewed', 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}
            return bridge.quiescent_since_checkpoint(io.BytesIO(body + self.history(*tail).getvalue()), SESSION, WORKSPACE, review)
        checked([use, result, final], note)
        # The protected prefix already attests its disposition. The notice
        # cannot certify any current task, queue, user request or approval.
        for bad in (text.replace('old-bg', 'foreign'), text.replace('bg-tool', 'foreign'),
                    text.replace('stopped', 'completed'), text+'\nDo new work',
                    text.replace('Background shell command', 'Unrecognized command')):
            with self.subTest(bad=bad), self.assertRaises(Denied):
                checked([use, result, final], {**note, 'message': {'role': 'user', 'content': bad}})
        for prefix in ([final], [use, {**result, 'sourceToolAssistantUUID': 'wrong'}, final],
                       [use, {**result, 'toolUseResult': {'backgroundTaskId': 'wrong'}}, final],
                       [{**use, 'isSidechain': True}, result, final],
                       [{**use, 'cwd': WORKSPACE+'-foreign'}, result, final]):
            with self.subTest(prefix=prefix), self.assertRaises(Denied): checked(prefix, note)
        for pending in ({'type': 'queue-operation', 'operation': 'enqueue'},
                        {'type': 'user', 'message': {'role': 'user', 'content': 'new work'}},
                        {'type': 'assistant', 'message': {'role': 'assistant', 'content':
                         [{'type': 'tool_use', 'id': 'pending'}]}},
                        {'type': 'assistant', 'message': {'role': 'assistant', 'content':
                         [{'type': 'tool_use', 'id': 'bg-tool'}]}}, result):
            with self.subTest(pending=pending), self.assertRaises(Denied):
                checked([use, result, final], pending, note)
        with self.assertRaises(Denied):
            checked([use, result, final], {**note, 'origin': {'kind': 'human'}})
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(use, result, final, note), SESSION, WORKSPACE)

    def test_guarded_history_accepts_completed_turn_and_balanced_tools_queue(self):
        bridge.quiescent_history(self.history(
            {'type': 'queue-operation', 'operation': 'enqueue'},
            {'type': 'queue-operation', 'operation': 'dequeue'},
            {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'tool-1'}], 'stop_reason': 'tool_use'}},
            {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tool-1'}]}},
            {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}], 'stop_reason': 'end_turn'}},
            {'type': 'bridge-session'}), SESSION, WORKSPACE)

    def test_guarded_history_holds_unfinished_foreign_queue_task_and_malformed_records(self):
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        for rows in (
            [], [{'type': 'user', 'message': {'role': 'user', 'content': 'unfinished'}}],
            [{'type': 'queue-operation', 'operation': 'enqueue'}, final],
            [{'type': 'queue-operation', 'operation': 'dequeue'}, final],
            [{'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'pending'}]}}, final],
            [{'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'unknown'}]}}, final],
            [{**final, 'sessionId': 'other'}], [{**final, 'cwd': WORKSPACE + '-other'}], [{**final, 'isSidechain': True}],
            [{'type': 'new-upstream-format'}, final],
            [{'type': 'user', 'message': {'role': 'user', 'content': '<task-notification>pending'}}, final],
            [{'type': 'attachment', 'attachment': {'type': 'task_notification'}}, final],
        ):
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*rows), SESSION, WORKSPACE)

    def test_guarded_history_accepts_exact_absorbed_mid_turn_removal(self):
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        removal = {'type': 'queue-operation', 'operation': 'remove', 'reason': 'absorbed_mid_turn',
                   'content': 'steering fixture', 'commandUuid': SESSION,
                   'deliveryId': '98b493a3-a1a4-4ef2-b7da-b9bf48ece0ff'}
        bridge.quiescent_history(self.history(
            {'type': 'queue-operation', 'operation': 'enqueue', 'content': 'steering fixture'},
            removal, final), SESSION, WORKSPACE)

    def test_guarded_history_removal_never_clears_ambiguous_or_unfinished_work(self):
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        enqueue = {'type': 'queue-operation', 'operation': 'enqueue', 'content': 'steering fixture'}
        removal = {'type': 'queue-operation', 'operation': 'remove', 'reason': 'absorbed_mid_turn',
                   'content': 'steering fixture', 'commandUuid': SESSION, 'deliveryId': SESSION}
        cases = [
            [removal, final], [enqueue, enqueue, removal, final],
            [enqueue, removal], [enqueue, removal, removal, final],
            [enqueue, {**enqueue, 'content': 'still queued'}, removal, final],
            [enqueue, removal, {'type': 'assistant', 'message': {'role': 'assistant', 'content':
                [{'type': 'tool_use', 'id': 'pending'}], 'stop_reason': 'tool_use'}}, final],
        ]
        for field, bad in [('reason', 'cancelled'), ('reason', 'unknown'), ('content', 'other'),
                           ('content', ''), ('content', None), ('commandUuid', None),
                           ('commandUuid', 'not-a-uuid'), ('deliveryId', False)]:
            cases.append([enqueue, {**removal, field: bad}, final])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*rows), SESSION, WORKSPACE)

    def test_fresh_start_requires_exact_protected_owner_manifest_and_unused_native_id(self):
        value = {'schema': 'ccrelay.personal_claude_start.v1', 'session_id': SESSION, 'workspace': WORKSPACE,
                 'source_writer': 'owner_switch', 'uncertain_actions': [], 'history': None, 'profile': str(bridge.OWNER / '.claude')}
        path = '/mnt/c/ProgramData/OracovaNativeRemote/claude-connector-' + 'a' * 32 + '/handoff-' + SESSION + '.json'
        with mock.patch.object(bridge, 'read_pinned', return_value=(None, value)), \
                mock.patch.object(bridge.Path, 'exists', return_value=False), mock.patch.object(bridge.Path, 'is_symlink', return_value=False):
            history, metadata = bridge.checked_handoff(path, 'a' * 64, WORKSPACE, SESSION)
            self.assertTrue(str(history).endswith(SESSION + '.jsonl')); self.assertIsNone(metadata)
        for key, bad in [('source_writer', 'agent'), ('profile', '/tmp/empty-home'), ('session_id', 'other'),
                         ('history', {}), ('uncertain_actions', ['unconfirmed']), ('workspace', WORKSPACE + '-other')]:
            with self.subTest(key=key), mock.patch.object(bridge, 'read_pinned', return_value=(None, {**value, key: bad})), self.assertRaises(Denied):
                bridge.checked_handoff(path, 'a' * 64, WORKSPACE, SESSION)
        for exists, link in [(True, False), (False, True)]:
            with mock.patch.object(bridge, 'read_pinned', return_value=(None, value)), \
                    mock.patch.object(bridge.Path, 'exists', return_value=exists), mock.patch.object(bridge.Path, 'is_symlink', return_value=link), self.assertRaises(Denied):
                bridge.checked_handoff(path, 'a' * 64, WORKSPACE, SESSION)

    def test_reviewed_prefix_is_authenticated_not_reinterpreted(self):
        # An owner-reviewed old native format must not turn into pending work
        # merely because today's parser doesn't understand that historical row.
        prefix = self.history({'type': 'old-reviewed-native-format'}).getvalue()
        review = {'path': '/unused', 'bytes': len(prefix), 'sha256': hashlib.sha256(prefix).hexdigest()}
        bridge.quiescent_since_checkpoint(io.BytesIO(prefix), SESSION, WORKSPACE, review)
        tail = self.history({'type': 'assistant', 'message': {'role': 'assistant',
                            'content': [], 'stop_reason': 'end_turn'}}).getvalue()
        bridge.quiescent_since_checkpoint(io.BytesIO(prefix + tail), SESSION, WORKSPACE, review)
        for changed in (prefix[:-1], b'x' + prefix[1:]):
            with self.subTest(changed=changed), self.assertRaises(Denied):
                bridge.quiescent_since_checkpoint(io.BytesIO(changed + tail), SESSION, WORKSPACE, review)

    def test_reviewed_prefix_never_waives_appended_uncertainty(self):
        prefix = self.history({'type': 'old-reviewed-native-format'}).getvalue()
        review = {'path': '/unused', 'bytes': len(prefix), 'sha256': hashlib.sha256(prefix).hexdigest()}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        for rows in ([{'type': 'queue-operation', 'operation': 'enqueue'}, final],
                     [{'type': 'assistant', 'message': {'role': 'assistant', 'content':
                         [{'type': 'tool_use', 'id': 'still-running'}], 'stop_reason': 'tool_use'}}, final],
                     [{'type': 'user', 'message': {'role': 'user', 'content': 'not finished'}}],
                     [{'type': 'new-unknown-record'}, final],
                     [{'type': 'user', 'message': {'role': 'user', 'content': '<task-notification>pending'}}, final],
                     [{**final, 'sessionId': 'foreign'}], [{**final, 'cwd': '/unapproved'}]):
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_since_checkpoint(io.BytesIO(prefix + self.history(*rows).getvalue()), SESSION, WORKSPACE, review)
        with self.assertRaises(Denied):
            bridge.quiescent_since_checkpoint(io.BytesIO(prefix), SESSION, WORKSPACE, None)

    def test_reviewed_terminal_prefix_survives_metadata_only_restart(self):
        prefix = self.history({'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}).getvalue()
        review = {'path': '/fixture', 'bytes': len(prefix), 'sha256': hashlib.sha256(prefix).hexdigest()}
        metadata = self.history({'type': 'bridge-session'}, {'type': 'cost-state'}, {'type': 'mode'}).getvalue()
        bridge.quiescent_since_checkpoint(io.BytesIO(prefix + metadata), SESSION, WORKSPACE, review)
        with self.assertRaises(Denied):
            bridge.quiescent_since_checkpoint(io.BytesIO(metadata), SESSION, WORKSPACE, None)
        for pending in (
                {'type': 'queue-operation', 'operation': 'enqueue', 'content': 'not consumed'},
                {'type': 'user', 'message': {'role': 'user', 'content': 'unfinished'}},
                {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'pending'}], 'stop_reason': 'tool_use'}}):
            with self.subTest(pending=pending), self.assertRaises(Denied):
                bridge.quiescent_since_checkpoint(io.BytesIO(prefix + metadata + self.history(pending).getvalue()), SESSION, WORKSPACE, review)

    def test_background_recovery_requires_native_terminal_notification(self):
        use = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'tool-bg'}], 'stop_reason': 'tool_use'}}
        result = {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tool-bg',
                    'content': 'Command running in background with ID: task1. Output is being written.'}]}}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        for status in ('completed', 'failed', 'killed'):
            text = '<task-notification><task-id>task1</task-id><tool-use-id>tool-bg</tool-use-id><status>' + status + '</status></task-notification>'
            note = {'type': 'user', 'origin': {'kind': 'task-notification', 'producer': 'session-task'},
                    'message': {'role': 'user', 'content': text}}
            bridge.quiescent_history(self.history(use, result, note, final), SESSION, WORKSPACE)
            for invalid in ({**note, 'origin': {'kind': 'human'}},
                            {**note, 'message': {'role': 'user', 'content': text.replace('tool-bg', 'wrong-tool')}},
                            {**note, 'message': {'role': 'user', 'content': text.replace(status, 'running')}}):
                with self.subTest(status=status, invalid=invalid), self.assertRaises(Denied):
                    bridge.quiescent_history(self.history(use, result, invalid, final), SESSION, WORKSPACE)
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(use, result, final), SESSION, WORKSPACE)

    def test_native_task_run_id_is_metadata_not_completion_or_authority(self):
        use = {'type': 'assistant', 'message': {'role': 'assistant', 'content':
            [{'type': 'tool_use', 'name': 'Bash', 'id': 'tool-bg'}]}}
        result = {'type': 'user', 'message': {'role': 'user', 'content':
            [{'type': 'tool_result', 'tool_use_id': 'tool-bg', 'content': 'Command running in background with ID: task1.'}]}}
        text = '<task-notification><task-id>task1</task-id><tool-use-id>tool-bg</tool-use-id><status>completed</status></task-notification>'
        origin = {'kind': 'task-notification', 'producer': 'session-task', 'runId': '0mwbcct9m-a2cbf8c2'}
        note = {'type': 'user', 'origin': origin, 'message': {'role': 'user', 'content': text}}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(use, result, note, final), SESSION, WORKSPACE)
        for bad in ({**origin, 'runId': None}, {**origin, 'runId': ''}, {**origin, 'runId': 'x'*101},
                    {**origin, 'runId': 'space not allowed'}, {**origin, 'approved': True}, {'kind': 'task-notification', 'runId': 'valid'},
                    {**origin, 'producer': 'human'}):
            with self.subTest(origin=bad), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(use, result, {**note, 'origin': bad}, final), SESSION, WORKSPACE)
        for body in (text.replace('task1', 'other'), text.replace('tool-bg', 'other'), text.replace('completed', 'running')):
            with self.subTest(body=body), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(use, result, {**note, 'message': {'role': 'user', 'content': body}}, final), SESSION, WORKSPACE)
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(use, result, note), SESSION, WORKSPACE)

    def test_async_agent_requires_correlated_launch_and_terminal_native_event(self):
        use = {'type': 'assistant', 'uuid': 'assistant-agent', 'message': {'role': 'assistant', 'content':
            [{'type': 'tool_use', 'name': 'Agent', 'id': 'tool-agent'}]}}
        result = {'type': 'user', 'sourceToolAssistantUUID': 'assistant-agent',
            'toolUseResult': {'isAsync': True, 'status': 'async_launched', 'agentId': 'agent1'},
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'tool-agent',
                'content': [{'type': 'text', 'text': 'Async agent launched successfully.'}]}]}}
        text = '<task-notification><task-id>agent1</task-id><tool-use-id>tool-agent</tool-use-id><status>completed</status><result>Task content is not approval.</result></task-notification>'
        note = {'type': 'user', 'origin': {'kind': 'task-notification', 'producer': 'session-task', 'runId': 'native-1'},
            'message': {'role': 'user', 'content': text}}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(use, result, note, final), SESSION, WORKSPACE)
        followup = {**note, 'message': {'role': 'user', 'content': text.replace('<tool-use-id>tool-agent</tool-use-id>', '')}}
        bridge.quiescent_history(self.history(use, result, note, followup, final), SESSION, WORKSPACE)
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(use, result, followup, final), SESSION, WORKSPACE)
        for bad in ({**result, 'sourceToolAssistantUUID': 'foreign'},
                    {**result, 'toolUseResult': {**result['toolUseResult'], 'isAsync': False}},
                    {**result, 'toolUseResult': {**result['toolUseResult'], 'agentId': 'other'}},
                    {**result, 'toolUseResult': {**result['toolUseResult'], 'status': 'running'}}):
            with self.subTest(result=bad), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(use, bad, note, final), SESSION, WORKSPACE)
        for rows in ((use, result, final), (note, final),
                     ({**use, 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash', 'id': 'tool-agent'}]}}, result, note, final)):
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*rows), SESSION, WORKSPACE)
        resume = {'type': 'assistant', 'message': {'role': 'assistant', 'content':
            [{'type': 'tool_use', 'name': 'SendMessage', 'id': 'resume-agent', 'input': {'to': 'agent1'}}]}}
        sent = {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'resume-agent'}]}}
        with self.assertRaises(Denied):
            bridge.quiescent_history(self.history(use, result, note, resume, sent, final), SESSION, WORKSPACE)
        bridge.quiescent_history(self.history(use, result, note, resume, sent, note, final), SESSION, WORKSPACE)

    def test_stop_requires_correlated_successful_bash_receipt(self):
        def use(name, uid, params):
            return {'type': 'assistant', 'uuid': uid, 'message': {'role': 'assistant', 'content': [
                {'type': 'tool_use', 'name': name, 'id': uid, 'input': params}]}}
        def result(uid, text, metadata):
            return {'type': 'user', 'sourceToolAssistantUUID': uid, 'toolUseResult': metadata,
                    'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': uid, 'content': text}]}}
        start = use('Bash', 'b', {})
        running = result('b', 'Command running in background with ID: abc', {})
        stop = use('TaskStop', 's', {'task_id': 'abc'})
        ack = result('s', 'ok', {'task_type': 'local_bash', 'task_id': 'abc', 'message': 'Successfully stopped task: abc (cmd)'})
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(start, running, stop, ack, final), SESSION, WORKSPACE)
        for bad in ({**ack, 'sourceToolAssistantUUID': 'wrong'},
                    {**ack, 'toolUseResult': {**ack['toolUseResult'], 'task_id': 'other'}},
                    {**ack, 'toolUseResult': {**ack['toolUseResult'], 'message': 'Could not stop'}}):
            with self.assertRaises(Denied):
                bridge.quiescent_history(self.history(start, running, stop, bad, final), SESSION, WORKSPACE)

    def test_delegated_task_notice_consumes_only_its_exact_pending_entry(self):
        notice = '<task-notification><task-id>child1</task-id><tool-use-id>child-tool</tool-use-id></task-notification>'
        enqueue = {'type': 'queue-operation', 'operation': 'enqueue', 'content': notice}
        remove = {**enqueue, 'operation': 'remove', 'reason': 'delivered_to_agent', 'timestamp': '2026-12-11'}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        def records(*rows):
            return io.BytesIO(b''.join(json.dumps({'sessionId': SESSION, **row}).encode() + b'\n' for row in rows))
        bridge.quiescent_history(records(enqueue, remove, final), SESSION, WORKSPACE)
        for rows in ((enqueue, final), (remove, final), (enqueue, enqueue, remove, final),
                     (enqueue, {**remove, 'reason': 'cancelled'}, final),
                     (enqueue, {**remove, 'content': notice.replace('child1', 'child2')}, final)):
            with self.assertRaises(Denied):
                bridge.quiescent_history(records(*rows), SESSION, WORKSPACE)

    def test_structured_absorbed_prompt_requires_matching_delivery_attachment(self):
        enqueue = {'type': 'queue-operation', 'operation': 'enqueue'}
        attachment = {'type': 'attachment', 'attachment': {'type': 'queued_command', 'source_uuid': SESSION,
            'delivery_id': SESSION, 'prompt': [{'type': 'text', 'text': 'already consumed'}]}}
        removal = {'type': 'queue-operation', 'operation': 'remove', 'reason': 'absorbed_mid_turn',
                   'commandUuid': SESSION, 'deliveryId': SESSION}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(enqueue, attachment, removal, final), SESSION, WORKSPACE)
        for rows in ((enqueue, removal, final), (enqueue, enqueue, attachment, removal, final),
                     (enqueue, attachment, {**removal, 'deliveryId': 'other'}, final),
                     (enqueue, attachment, {**removal, 'reason': 'canceled'}, final)):
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*rows), SESSION, WORKSPACE)

    def test_structured_text_queue_removal_matches_exact_plain_text_and_ids(self):
        enqueue = {'type': 'queue-operation', 'operation': 'enqueue'}
        attachment = {'type': 'attachment', 'attachment': {'type': 'queued_command', 'source_uuid': SESSION,
            'delivery_id': SESSION, 'prompt': [{'type': 'text', 'text': 'Continue this exact work'}]}}
        removal = {'type': 'queue-operation', 'operation': 'remove', 'reason': 'absorbed_mid_turn',
                   'commandUuid': SESSION, 'deliveryId': SESSION, 'content': 'Continue this exact work'}
        final = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(enqueue, attachment, removal, final), SESSION, WORKSPACE)
        for rows in ((enqueue, removal, final), (enqueue, enqueue, attachment, removal, final),
                     (enqueue, attachment, {**removal, 'deliveryId': 'foreign'}, final),
                     (enqueue, attachment, {**removal, 'content': 'Different work'}, final),
                     (enqueue, attachment, {**removal, 'reason': 'cancelled'}, final),
                     (enqueue, {**attachment, 'attachment': {**attachment['attachment'], 'prompt':
                         [{'type': 'text', 'text': 'Continue this exact work'}, {'type': 'image'}]}}, removal, final)):
            with self.subTest(rows=rows), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*rows), SESSION, WORKSPACE)

    def test_primary_turn_dequeues_ahead_of_confirmed_notices(self):
        q = {'type': 'queue-operation'}
        a, b = '<task-notification>A', '<task-notification>B'
        def remove(text, uid):
            return {**q, 'operation': 'remove', 'content': text, 'reason': 'absorbed_mid_turn',
                    'commandUuid': uid, 'deliveryId': uid}
        first = remove(a, SESSION)
        second = remove(b, '00000000-0000-4000-8000-000000000002')
        events = [{**q, 'operation': 'enqueue', 'content': x} for x in (a, b)]
        events += [{**q, 'operation': 'enqueue'}, {**q, 'operation': 'dequeue'}]
        user = {'type': 'user', 'origin': {'kind': 'human'}, 'turnOrigin': 'human', 'promptSource': 'sdk',
                'promptId': SESSION, 'turnPromptId': SESSION, 'message': {'role': 'user', 'content': 'Hello'}}
        end = {'type': 'assistant', 'message': {'role': 'assistant', 'content': [], 'stop_reason': 'end_turn'}}
        bridge.quiescent_history(self.history(*events, user, first, second, end), SESSION, WORKSPACE)
        for tail in ((first, second), (user, first), (user, first, {**q, 'operation': 'dequeue'}),
                     (user, first, remove(b, SESSION)), (user, {**first, 'reason': 'cancelled'}, second)):
            with self.subTest(tail=tail), self.assertRaises(Denied):
                bridge.quiescent_history(self.history(*events, *tail, end), SESSION, WORKSPACE)

    def test_reviewed_prefix_requires_full_record_boundary_and_exact_digest(self):
        for prefix in (b'partial', b'{}'):
            review = {'path': '/unused', 'bytes': len(prefix), 'sha256': hashlib.sha256(prefix).hexdigest()}
            with self.assertRaises(Denied):
                bridge.quiescent_since_checkpoint(io.BytesIO(prefix), SESSION, WORKSPACE, review)
        for count, digest in ((True, 'a'*64), (0, 'a'*64), (1, 'invalid')):
            with self.assertRaises(Denied):
                bridge.quiescent_since_checkpoint(io.BytesIO(b'{}\n'), SESSION, WORKSPACE,
                                                  {'path': '/unused', 'bytes': count, 'sha256': digest})

    def test_model_is_a_literal_not_an_additional_option_or_prompt(self):
        for model in ('opus\n--continue', '--fork-session', 'opus;whoami', 'opus sonnet', 1):
            with self.subTest(model=model), mock.patch.object(bridge, 'require_owner'), mock.patch.object(bridge.subprocess, 'Popen') as launch, self.assertRaises(Denied):
                bridge.run(WORKSPACE, SESSION, '/unused', 'a' * 64, model=model)
            launch.assert_not_called()

    def test_fresh_id_appearing_after_the_lease_never_resumes_or_replaces_it(self):
        lease = mock.Mock()
        with mock.patch.object(bridge, 'require_owner'), mock.patch.object(bridge, 'attest_workspaces', return_value=mock.Mock()), \
                mock.patch.object(bridge, 'checked_handoff', return_value=(Path('/synthetic-history'), None)), \
                mock.patch.object(bridge, 'read_pinned', return_value=(None, None)), mock.patch.object(bridge, 'acquire_lease', return_value=lease), \
                mock.patch.object(bridge.Path, 'exists', return_value=True), mock.patch.object(bridge.subprocess, 'Popen') as launch, self.assertRaises(Denied):
            bridge.run(WORKSPACE, SESSION, '/synthetic-checkpoint', 'a' * 64, model='opus')
        launch.assert_not_called(); lease.close.assert_called_once()

    def handoff(self):
        return {'schema': 'ccrelay.personal_claude_handoff.v1', 'session_id': SESSION, 'workspace': WORKSPACE,
                'source_writer': 'quiesced', 'uncertain_actions': [], 'profile': str(bridge.OWNER / '.claude'),
                'history': {'path': str(bridge.OWNER / '.claude/projects' / '-Users-pouya--openclaw-workspace-duts' / (SESSION + '.jsonl')),
                            'bytes': 1234, 'sha256': 'a' * 64}}

    def test_exact_quiesced_native_handoff_and_no_fresh_session(self):
        value = self.handoff()
        self.assertEqual(str(bridge.validate_handoff(value, WORKSPACE, SESSION)), value['history']['path'])
        for key, bad in [('schema','v2'), ('session_id','other'), ('workspace',WORKSPACE+'-other'),
                         ('source_writer','running'), ('uncertain_actions',['unconfirmed-action']),
                         ('uncertain_actions',{}), ('profile','/tmp/empty-home')]:
            with self.subTest(key=key), self.assertRaises(Denied):
                bridge.validate_handoff({**value,key:bad}, WORKSPACE, SESSION)

    def test_handoff_exact_fields_and_original_target_transcript(self):
        value = self.handoff()
        for bad in ({**value,'role':'reviewer'}, {key:item for key,item in value.items() if key != 'uncertain_actions'}):
            with self.assertRaises(Denied): bridge.validate_handoff(bad, WORKSPACE, SESSION)
        for key, bad in [('path','/tmp/history.jsonl'), ('bytes',True), ('bytes',0), ('sha256','g'*64)]:
            with self.subTest(key=key), self.assertRaises(Denied):
                bridge.validate_handoff({**value,'history':{**value['history'],key:bad}}, WORKSPACE, SESSION)

    def test_protected_checkpoint_path_is_exact_and_checked_before_history_reads(self):
        for path in ('/tmp/handoff.json', '/mnt/c/Users/pou/handoff.json',
                     '/mnt/c/ProgramData/OracovaNativeRemote/claude-connector-'+'a'*32+'/handoff-other.json'):
            with self.subTest(path=path), mock.patch.object(bridge,'read_pinned') as read, self.assertRaises(Denied):
                bridge.checked_handoff(path,'a'*64,WORKSPACE,SESSION)
            read.assert_not_called()

    def test_known_unreconciled_legacy_task_cannot_resume_with_auth(self):
        for value in ('', SESSION.upper(), 'not-a-uuid', bridge.HELD_SESSION):
            with self.subTest(session=value), self.assertRaises((Denied,ValueError)):
                bridge.launch_arguments(value)

    def test_native_arguments_keep_profile_customizations_and_exact_pin(self):
        args = bridge.launch_arguments(SESSION)
        self.assertIn('--resume='+SESSION,args)
        self.assertIn('--replay-user-messages',args)
        self.assertIn('--include-partial-messages',args)
        self.assertIn('--setting-sources=user,project,local',args)
        self.assertEqual(args[args.index('--permission-prompt-tool')+1],'stdio')
        for bad in ('--session-id','--fork-session','--continue','--safe-mode','--tools','--strict-mcp-config','--mcp-config','--model','--no-session-persistence'):
            self.assertNotIn(bad,args)
        settings = json.loads(args[args.index('--settings')+1])
        self.assertNotIn('disableAllHooks',settings)
        self.assertEqual(settings['env']['CLAUDE_CODE_RESUME_INTERRUPTED_TURN'],'0')

    def test_full_access_requires_explicit_owner_policy_not_profile_default(self):
        for full, expected in ((False,'default'), (True,'bypassPermissions')):
            args = bridge.launch_arguments(SESSION,full)
            self.assertEqual(args[args.index('--permission-mode')+1],expected)
        for value in ('false',1,None):
            with self.assertRaises(Denied): bridge.launch_arguments(SESSION,value)

    def test_kernel_lease_prevents_a_second_bridge_until_inherited_fd_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            owner = Path(directory)
            original_lstat, original_fstat = Path.lstat, os.fstat
            def directory_metadata(path,*args,**kwargs):
                result = original_lstat(path,*args,**kwargs)
                return SimpleNamespace(st_mode=result.st_mode,st_uid=1000)
            def file_metadata(fd):
                result = original_fstat(fd)
                return SimpleNamespace(st_mode=result.st_mode,st_uid=1000,st_nlink=result.st_nlink,
                                       st_dev=result.st_dev,st_ino=result.st_ino)
            with mock.patch.object(bridge,'OWNER',owner), mock.patch.object(bridge.Path,'lstat',directory_metadata), \
                    mock.patch.object(bridge.os,'fstat',file_metadata):
                first = bridge.acquire_lease(SESSION)
                inherited = os.dup(first.fileno())
                try:
                    with self.assertRaises(BlockingIOError): bridge.acquire_lease(SESSION)
                    first.close()
                    with self.assertRaises(BlockingIOError): bridge.acquire_lease(SESSION)
                finally:
                    first.close(); os.close(inherited)
                next_owner = bridge.acquire_lease(SESSION)
                next_owner.close()

    def test_history_change_after_lease_acquisition_closes_lease_without_native_resume(self):
        before = SimpleNamespace(st_dev=1,st_ino=2,st_mode=stat.S_IFREG|0o600,st_uid=1000,st_gid=1000,
                                 st_size=123,st_mtime_ns=1,st_ctime_ns=1)
        changed = SimpleNamespace(**{**vars(before),'st_ino':3})
        lease = mock.Mock()
        with mock.patch.object(bridge,'require_owner'),mock.patch.object(bridge,'attest_workspaces',return_value=mock.Mock()), \
                mock.patch.object(bridge,'checked_handoff',return_value=(Path('/synthetic-transcript'),before)), \
                mock.patch.object(bridge,'read_pinned',return_value=(before,None)), mock.patch.object(bridge,'acquire_lease',return_value=lease), \
                mock.patch.object(bridge.Path,'lstat',return_value=changed),mock.patch.object(bridge.subprocess,'Popen') as launch,self.assertRaises(Denied):
            bridge.run(WORKSPACE,SESSION,'/synthetic-checkpoint','a'*64)
        launch.assert_not_called()
        lease.close.assert_called_once()

    def test_launch_env_never_copies_parent_tokens_or_creates_diagnostic_home(self):
        with mock.patch.dict(os.environ,{'ANTHROPIC_API_KEY':'PRIVATE-FIXTURE','CCRELAY_BOT_TOKEN':'PRIVATE-FIXTURE','WSLENV':'PRIVATE-FIXTURE',
                                       'CLAUDE_CONFIG_DIR':'/tmp/wrong-global-config'}):
            environment = bridge.launch_environment()
        self.assertEqual(environment['HOME'],str(bridge.OWNER))
        self.assertNotIn('CLAUDE_CONFIG_DIR',environment)
        self.assertFalse(set(environment)&{'ANTHROPIC_API_KEY','CCRELAY_BOT_TOKEN','WSLENV'})
        self.assertNotIn('PRIVATE-FIXTURE',json.dumps(environment))

    def test_pin_uses_same_no_follow_inode_and_strict_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'checkpoint'
            body = json.dumps(self.handoff()).encode()
            path.write_bytes(body)
            metadata,value = bridge.read_pinned(path,hashlib.sha256(body).hexdigest(),load_json=True)
            self.assertEqual(metadata.st_size,len(body))
            self.assertEqual(value,self.handoff())
            with self.assertRaises(Denied): bridge.read_pinned(path,'0'*64)
            alias = Path(directory)/'alias'; alias.symlink_to(path)
            with self.assertRaises(OSError): bridge.read_pinned(alias,hashlib.sha256(body).hexdigest())
            path.write_bytes(b'{"key":1,"key":2}')
            with self.assertRaises(Denied): bridge.read_pinned(path,hashlib.sha256(path.read_bytes()).hexdigest(),load_json=True)

    def test_handoff_size_is_bounded_before_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'large'
            path.write_bytes(b'x'*65537)
            with self.assertRaises(Denied): bridge.read_pinned(path,hashlib.sha256(path.read_bytes()).hexdigest(),load_json=True)

    def test_native_framing_preserves_complete_data_and_rejects_duplicate_or_invalid_utf8(self):
        frame = {'type':'user','message':{'role':'user','content':'🙂'},'session_id':SESSION}
        self.assertEqual(bridge.decode_frame(json.dumps(frame).encode()),frame)
        for body in (b'',b'[]',b'{"type":"user","type":"assistant"}',b'{"number":NaN}',b'\xff',b'x'*2_097_153):
            with self.subTest(body=body[:50]), self.assertRaises((Denied,ValueError,UnicodeError)):
                bridge.decode_frame(body)

    def test_oversized_pdf_observer_preserves_tool_receipt_and_input_limit(self):
        data = 'A' * 1_500_000
        result = {'type': 'tool_result', 'tool_use_id': 'read-pdf', 'is_error': False, 'content': [
            {'type':'document','source':{'type':'base64','data':data}}]}
        frame = {'type':'user','session_id':SESSION,'message':{'content':[result]},'tool_use_result':{'data':data}}
        raw = json.dumps(frame).encode()
        receipt = json.loads(bridge.observer_line(raw, SESSION))['message']['content'][0]
        self.assertEqual((receipt['tool_use_id'],receipt['is_error']), ('read-pdf',False))
        self.assertNotIn(data,str(receipt))
        with self.assertRaises(Denied): bridge.decode_frame(raw)
        with self.assertRaises(Denied): bridge.observer_line(raw, 'another-session')
        self.assertEqual(bridge.decode_frame(raw,bridge.MAXIMUM_NATIVE_RECORD_BYTES),frame)
        final = b'{"type":"result","result":"done"}'
        self.assertEqual(bridge.observer_line(final,SESSION),final)

    def test_unapproved_handoff_or_owner_fails_before_native_spawn(self):
        for gate in ('require_owner','attest_workspaces','checked_handoff'):
            with mock.patch.object(bridge,'require_owner'),mock.patch.object(bridge,'attest_workspaces'), \
                    mock.patch.object(bridge,'checked_handoff'),mock.patch.object(bridge,gate,side_effect=Denied), \
                    mock.patch.object(bridge.subprocess,'Popen') as launch,self.assertRaises(Denied):
                bridge.run(WORKSPACE,SESSION,'/tmp/not-approved','a'*64)
            launch.assert_not_called()

    def forward_fixture(self, reads, *, exited=False):
        selector = mock.Mock()
        selector.select.side_effect = [[(SimpleNamespace(fd=100 if label=='parent' else 200,data=label),None)] for label,_ in reads]
        child = SimpleNamespace(stdin=SimpleNamespace(fileno=lambda:201),stdout=SimpleNamespace(fileno=lambda:200),poll=lambda:0 if exited else None)
        workspace, native, write = mock.Mock(),mock.Mock(),mock.Mock()
        with mock.patch.object(bridge.os,'read',side_effect=[body for _,body in reads]),mock.patch.object(bridge,'write_frame',write):
            bridge.forward(selector,child,100,101,{'type':'ccrelay_claude_ready'},workspace,native,SESSION)
        return workspace,native,write

    def test_native_final_frame_is_drained_even_if_child_has_already_exited(self):
        body = b'{"type":"result","result":"complete"}\n'
        _,native,write = self.forward_fixture([('native',body),('native',b'')],exited=True)
        self.assertEqual(write.call_args_list[1].args[:2],(101,body))
        native.assert_any_call(True)
        self.assertEqual(write.call_count,2) # Ready + unchanged final frame.

    def test_parent_input_is_forwarded_once_without_new_ids_or_replay(self):
        body = json.dumps({'type':'user','session_id':SESSION,'message':{'role':'user','content':'hello'}}).encode()+b'\n'
        _,_,write = self.forward_fixture([('parent',body),('parent',b'')])
        self.assertEqual(write.call_args_list[1].args[:2],(201,body))
        self.assertEqual(write.call_count,2)

    def test_foreign_session_partial_eof_and_oversized_frame_fail_closed(self):
        for reads in ([('parent',b'{"type":"user","session_id":"other"}\n')],
                      [('native',b'{"type":"result"'),('native',b'')],
                      [('parent',b'x'*2_097_153)]):
            with self.assertRaises(Denied): self.forward_fixture(reads)

    def observation_fixture(self):
        image = SimpleNamespace(st_dev=1,st_ino=2,st_mode=stat.S_IFREG|0o700,st_uid=1000,st_gid=1000,
                                st_size=123,st_mtime_ns=1,st_ctime_ns=1)
        lease = SimpleNamespace(fileno=lambda:40)
        child = SimpleNamespace(pid=123,poll=mock.Mock(return_value=None))
        identity = SimpleNamespace(st_dev=1,st_ino=3)
        def read_text(path,*args,**kwargs):
            return 'Uid:\t1000\t1000\t1000\t1000\n' if path.name == 'status' else 'process-generation-fixture'
        def metadata(path,*args,**kwargs):
            return image if path.name == 'exe' else identity
        return image,lease,child,identity,read_text,metadata

    def test_native_observation_requires_actual_uid_image_generation_and_inherited_fd(self):
        image,lease,child,identity,read_text,metadata = self.observation_fixture()
        with mock.patch.object(bridge.Path,'read_text',read_text),mock.patch.object(bridge.Path,'stat',metadata), \
                mock.patch.object(bridge.Path,'lstat',return_value=image),mock.patch.object(bridge.os,'fstat',return_value=identity), \
                mock.patch.object(bridge,'proc_stat',return_value='10') as generation:
            observed,verify = bridge.native_observation(child,image,lease)
            self.assertEqual(observed,'10')
            verify()
            with mock.patch.object(bridge.Path,'read_text',return_value='Uid:\t0\t0\t0\t0\n'),self.assertRaises(Denied): verify()
            with mock.patch.object(bridge.Path,'stat',return_value=SimpleNamespace(st_dev=1,st_ino=99)),self.assertRaises(Denied): verify()
            with mock.patch.object(bridge.Path,'stat',side_effect=[image,SimpleNamespace(st_dev=1,st_ino=99)]),self.assertRaises(Denied): verify()
            generation.return_value = '11'
            with self.assertRaises(Denied): verify()

    def test_procfs_exit_race_allows_only_confirmed_owned_terminal_output(self):
        image,lease,child,identity,read_text,metadata = self.observation_fixture()
        with mock.patch.object(bridge.Path,'read_text',read_text),mock.patch.object(bridge.Path,'stat',metadata), \
                mock.patch.object(bridge.Path,'lstat',return_value=image),mock.patch.object(bridge.os,'fstat',return_value=identity), \
                mock.patch.object(bridge,'proc_stat',return_value='10'):
            _,verify = bridge.native_observation(child,image,lease)
            with mock.patch.object(bridge.Path,'read_text',side_effect=FileNotFoundError):
                with self.assertRaises(FileNotFoundError): verify(True) # No terminal evidence.
                child.poll.side_effect = [None,0]
                verify(True) # The original child exited during the procfs read.
                child.poll.side_effect = [None,0]
                with self.assertRaises(Denied): verify(False) # Never forward input after exit.

    def test_owned_child_cleanup_closes_input_and_never_restarts(self):
        child = SimpleNamespace(pid=123,stdin=io.BytesIO(),wait=mock.Mock(return_value=0))
        with mock.patch.object(bridge.os,'killpg') as kill:
            bridge.stop_owned(child)
        self.assertTrue(child.stdin.closed)
        child.wait.assert_called_once_with(timeout=10)
        kill.assert_not_called()

    def test_owned_cleanup_escalation_targets_only_original_child_group(self):
        child = SimpleNamespace(pid=123,stdin=io.BytesIO(),wait=mock.Mock(side_effect=[subprocess.TimeoutExpired('owned',10),subprocess.TimeoutExpired('owned',5),-9]))
        with mock.patch.object(bridge.os,'killpg') as kill:
            bridge.stop_owned(child)
        self.assertEqual(kill.call_args_list,[mock.call(123,signal.SIGTERM),mock.call(123,signal.SIGKILL)])
        self.assertTrue(child.stdin.closed)

    def test_owned_cleanup_reaps_same_child_when_group_exits_before_signal(self):
        child = SimpleNamespace(pid=123,stdin=io.BytesIO(),wait=mock.Mock(side_effect=[subprocess.TimeoutExpired('owned',10),0]))
        with mock.patch.object(bridge.os,'killpg',side_effect=ProcessLookupError) as kill:
            bridge.stop_owned(child)
        kill.assert_called_once_with(123,signal.SIGTERM)
        self.assertEqual(child.wait.call_args_list,[mock.call(timeout=10),mock.call(timeout=5)])

    def test_parent_death_guard_refuses_pid_race(self):
        libc = SimpleNamespace(prctl=mock.Mock(return_value=0))
        with mock.patch.object(bridge.ctypes,'CDLL',return_value=libc),mock.patch.object(bridge.os,'getppid',return_value=2), \
                mock.patch.object(bridge.os,'_exit',side_effect=RuntimeError) as exit_process,self.assertRaises(RuntimeError):
            bridge.child_guard(1)
        libc.prctl.assert_called_once_with(1,signal.SIGTERM,0,0,0)
        exit_process.assert_called_once_with(126)


if __name__ == '__main__':
    unittest.main()
