"""隔离验证定时取源的跨轮状态；不请求 GitHub 或远端 Git。"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import public_git
import sync_content as sync
import sync_probe as probe
from test_content_sync import source
import update_contest_engine as engine


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.record = self.root/'network.json'
        self.output = self.root/'outputs'
        self.summary = self.root/'summary'
        self.enterContext(patch.object(probe, 'EVIDENCE', self.record))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(sync, 'ROOT', self.root))
        self.enterContext(patch.object(sys, 'argv', ['sync_probe.py', '--check-site']))
        self.env = self.enterContext(patch.dict(os.environ, {
            'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_RUN_ATTEMPT': '1',
            'GITHUB_REPOSITORY': probe.REPOSITORY, 'GITHUB_REF': 'refs/heads/main',
            'GITHUB_WORKFLOW_REF': f'{probe.REPOSITORY}/{probe.WORKFLOW}@refs/heads/main',
            'GITHUB_SHA': 'a'*40, 'GITHUB_WORKFLOW_SHA': 'a'*40,
            'GITHUB_OUTPUT': str(self.output), 'GITHUB_STEP_SUMMARY': str(self.summary),
            'EVIDENCE_ID': '123', 'EVIDENCE_DIGEST': '1'*64,
        }))
        self.api = self.enterContext(patch.object(probe, 'actions', side_effect=self.history))
        self.round(10)

    def round(self, number, *, deferred=False):
        self.env.update(GITHUB_RUN_ID=str(100+number), GITHUB_RUN_NUMBER=str(number))
        self.record.unlink(missing_ok=True)
        self.output.write_text('')
        now = datetime.now(timezone.utc)
        self.end = (now-timedelta(hours=2)).isoformat()
        common = dict(repository={'full_name': probe.REPOSITORY}, head_repository={'full_name': probe.REPOSITORY},
                      path=probe.WORKFLOW, head_branch='main', run_attempt=1, event='schedule', workflow_id=1)
        self.current = dict(common, id=100+number, run_number=number, head_sha='a'*40, status='in_progress',
                            run_started_at=(now-timedelta(minutes=2)).isoformat())
        self.previous = dict(common, id=99+number, run_number=number-1, head_sha='b'*40,
                             status='completed', updated_at=self.end)
        self.job = dict(name='detect', id=1000, head_sha='b'*40, head_branch='main', run_attempt=1,
                        run_id=99+number, status='completed', conclusion='success', steps=[
                            dict(name=probe.RESET, status='completed', completed_at=self.end,
                                 conclusion='skipped' if deferred else 'success'),
                            dict(name=probe.DEFER, status='completed', completed_at=self.end,
                                 conclusion='success' if deferred else 'skipped')])

    def history(self, path):
        if path == 'workflows/content.yml/runs?per_page=2':
            return {'workflow_runs': [self.current, self.previous]}
        self.assertEqual(path, f"runs/{self.previous['id']}/attempts/1/jobs?per_page=100")
        return {'total_count': 1, 'jobs': [self.job]}

    def outage(self, repository=sync.REPOSITORY):
        # 通过实际重试循环产生类型化异常，不从错误文本推测。
        def run(root, args, *rest, **options):
            if args[0] == 'init':
                return b''
            raise public_git._Transient('超时')
        def resolve():
            return public_git.git(self.root, 'ls-remote', repository, 'HEAD')
        with patch.object(public_git, '_run', side_effect=run), patch.object(public_git, 'time', monotonic=time.monotonic), \
                patch.object(sync, 'resolve_source', side_effect=resolve):
            probe.detect()

    def test_first_then_consecutive_then_recovered(self):
        self.previous['event'] = 'workflow_dispatch'
        self.outage()
        self.assertEqual(self.output.read_text(), 'network_exhausted=true\n')
        self.assertFalse((self.root/'local/content-source').exists())
        probe.authorize()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            probe.confirm()
        receipt = json.loads(self.record.read_bytes())
        self.assertEqual((receipt['state'], receipt['source'], receipt['previous']['id']),
                         ('deferred', 'cnb-content', 109))
        self.assertIn('/runs/110/artifacts/123', self.summary.read_text())
        self.assertIn('deferred', stdout.getvalue())
        self.assertNotIn('unchanged', stdout.getvalue())
        # 新工作区没有任何历史制品、缓存或收据；上轮总体绿色也不能算成功取源。
        for repo in [sync.REPOSITORY, engine.REPOSITORY]:
            self.round(11, deferred=True)
            self.outage(repo)
            with self.assertRaisesRegex(RuntimeError, '上轮 #10'):
                probe.authorize()
        self.round(12)
        self.job['conclusion'] = 'failure'
        self.outage()
        with self.assertRaises(RuntimeError):
            probe.authorize()
        self.round(13)
        current = source()
        channel = {'version': current['version'], 'sha256': current['manifest_sha256']}
        with patch.object(sync, 'resolve_source', return_value=current) as fetch, \
                patch.object(sync, 'online_channel', return_value=(channel, '8'*64)), \
                patch.object(engine, 'deployed_lock', return_value={'commit': '1'*40}), \
                patch.object(engine, 'inspect', return_value={'selected_commit': '1'*40}) as inspect:
            probe.detect()
            fetch.assert_called_once()
            inspect.assert_called_once()
        self.assertIn('ready=true\nchanged=false', self.output.read_text())
        self.assertFalse(self.record.exists())
        self.round(14)
        self.outage(engine.REPOSITORY)
        probe.authorize()
        self.assertEqual(json.loads(self.record.read_bytes())['source'], 'github-engine')

    def test_manual_rerun_unknown_source_and_untrusted_context_fail(self):
        for key, value in [('GITHUB_RUN_ATTEMPT', '2'), ('GITHUB_EVENT_NAME', 'workflow_dispatch'),
                           ('GITHUB_REF', 'refs/heads/dev'), ('GITHUB_WORKFLOW_REF', 'other'),
                           ('GITHUB_WORKFLOW_SHA', 'b'*40), ('GITHUB_REPOSITORY', 'fork/repo')]:
            with self.subTest(key=key), patch.dict(self.env, {key: value}), self.assertRaises(RuntimeError):
                self.outage()
        with self.assertRaises(RuntimeError):
            self.outage('https://example.invalid/other.git')
        self.assertFalse(self.record.exists())
        self.api.assert_not_called()

    def test_permanent_validation_and_untyped_timeout_errors_propagate(self):
        for error in [PermissionError(), TimeoutError(), ValueError('来源锁'), RuntimeError('超时，重试次数耗尽')]:
            with patch.object(sync, 'resolve_source', side_effect=error), self.assertRaises(type(error)):
                probe.detect()
        self.assertFalse(self.record.exists())
        self.api.assert_not_called()

    def test_history_must_be_trusted_adjacent_recent_and_complete(self):
        for row, key, value in [
            ('current', 'id', 101), ('current', 'head_sha', 'b'*40), ('current', 'status', 'queued'),
            ('previous', 'run_number', 7), ('previous', 'event', 'pull_request'), ('previous', 'workflow_id', 2),
            ('previous', 'path', 'other'), ('previous', 'run_attempt', 2), ('previous', 'head_branch', 'dev'),
            ('previous', 'head_repository', {'full_name': 'fork/repo'}), ('previous', 'status', 'in_progress'),
            ('previous', 'updated_at', datetime.now(timezone.utc).isoformat()),
            ('previous', 'updated_at', (datetime.now(timezone.utc)-timedelta(days=3)).isoformat()),
            ('job', 'run_id', 100), ('job', 'name', 'other'), ('job', 'conclusion', 'cancelled'),
            ('job', 'steps', []), ('job', 'steps', self.job['steps']*2)]:
            with self.subTest(row=row, key=key), patch.dict(getattr(self, row), {key: value}), \
                    self.assertRaises(RuntimeError):
                probe.previous_success(probe.identity())
        self.api.side_effect = lambda _: {'workflow_runs': [self.current]}
        with self.assertRaises(RuntimeError):
            probe.previous_success(probe.identity())

    def test_bad_state_or_missing_upload_never_confirms(self):
        self.outage()
        with patch.object(probe, 'actions', side_effect=RuntimeError('HTTP 403')), self.assertRaises(RuntimeError):
            probe.authorize()
        with self.assertRaises(KeyError):
            probe.confirm()
        probe.authorize()
        for key in ['EVIDENCE_ID', 'EVIDENCE_DIGEST']:
            with patch.dict(self.env, {key: ''}), self.assertRaises(RuntimeError):
                probe.confirm()
        self.assertFalse(self.summary.exists())
        with patch.dict(self.env, {'GITHUB_STEP_SUMMARY': str(self.root)}), self.assertRaises(OSError):
            probe.confirm()
        with self.assertRaises(FileExistsError):
            self.outage()

    def test_evidence_and_output_write_errors_do_not_become_success(self):
        with patch.object(probe, 'EVIDENCE', self.root/'missing'/'network.json'), self.assertRaises(OSError):
            self.outage()
        with patch.dict(self.env, {'GITHUB_OUTPUT': str(self.root)}), self.assertRaises(OSError):
            self.outage()
        self.assertFalse(self.summary.exists())
        self.api.assert_not_called()

    def test_previous_attempt_must_be_proven_by_fresh_unique_markers(self):
        expired = (datetime.now(timezone.utc)-timedelta(hours=49)).isoformat()
        for edits in ({'completed_at': expired}, {'status': 'in_progress'}, {'conclusion': 'skipped'}):
            with patch.dict(self.job['steps'][0], edits), self.assertRaises(RuntimeError):
                probe.previous_success(probe.identity())
        for result in [{'total_count': 2, 'jobs': [self.job]},
                       {'total_count': 2, 'jobs': [self.job, self.job]}]:
            with patch.object(probe, 'actions', side_effect=[self.history('workflows/content.yml/runs?per_page=2'), result]), \
                    self.assertRaises(RuntimeError):
                probe.previous_success(probe.identity())

    def test_workflow_markers_and_artifact_must_not_ignore_failures(self):
        text = (ROOT/'.github/workflows/content.yml').read_text()
        for label in (probe.RESET, probe.DEFER):
            self.assertEqual(text.count('- name: '+label+'\n'), 1)
        network = text.split('id: source\n', 1)[1].split('id: stage-cache', 1)[0]
        self.assertNotIn('continue-on-error', network)
        self.assertIn('if-no-files-found: error', network)
        self.assertIn('steps.network-evidence.outputs.artifact-digest', network)
        self.assertLess(network.index('--authorize'), network.index('actions/upload-artifact'))
        self.assertLess(network.index('actions/upload-artifact'), network.index('--confirm'))
        self.assertIn("needs.detect.outputs.changed == 'true'", text)


class ActionsReadTest(unittest.TestCase):
    def test_reader_is_fixed_to_actions_api_and_fails_closed(self):
        with patch.dict(os.environ, ACTIONS_READ_TOKEN='test-only'), patch.object(probe, 'HTTPSConnection') as connect:
            client = connect.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"workflow_runs":[]}'
            self.assertEqual(probe.actions('workflows/content.yml/runs?per_page=2'), {'workflow_runs': []})
            connect.assert_called_once_with('api.github.com', timeout=15)
            self.assertEqual(client.request.call_args.args,
                             ('GET', '/repos/gakumas-web/gakumas-web/actions/workflows/content.yml/runs?per_page=2'))
            for status in [302, 401, 403, 429, 503, 200]:
                response.status = status
                response.read.return_value = b'invalid test-only'
                with self.assertRaises(RuntimeError) as error:
                    probe.actions('runs/109/attempts/1/jobs')
                self.assertNotIn('test-only', str(error.exception))
            client.request.side_effect = TimeoutError('test-only')
            with self.assertRaisesRegex(RuntimeError, '读取失败'):
                probe.actions('runs/109/attempts/1/jobs')
