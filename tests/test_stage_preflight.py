"""定时同步须重新解析本次固定的舞台表，不能只看失败缓存。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import contest_engine_block_receipt as receipt
import contest_engine_tables as tables
import freeze_contest_baseline as freeze
import sync_content as sync
import update_contest_engine as engine
from test_content_sync import engine_plan, release_bytes, source


class StagePreflightTest(unittest.TestCase):
    malformed = b'id,name,linkTurnCounts\n220,broken,221,merged,\n'

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root/'outputs'
        self.summary = self.root/'summary'
        self.fixed = self.root/'local/content-source/pages-source.json'
        self.env = self.enterContext(patch.dict(os.environ, {
            'GITHUB_OUTPUT': str(self.output), 'GITHUB_STEP_SUMMARY': str(self.summary),
            'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': '3'*40,
            'GITHUB_RUN_ID': '101', 'GITHUB_SERVER_URL': 'https://example.invalid',
            'GITHUB_REPOSITORY': 'test/web',
        }))
        self.enterContext(patch.object(sync, 'ROOT', self.root))
        self.enterContext(patch.object(receipt, 'ROOT', self.root))
        self.snapshot = self.enterContext(patch.object(engine, 'cached_snapshot',
                                                       return_value={receipt.STAGE_CSV: self.malformed}))
        self.plan = engine_plan()
        self.plan['lock']['files'] = {receipt.STAGE_CSV: receipt.digest(self.malformed)}
        self.enterContext(patch.object(engine, 'inspect', return_value=self.plan))
        self.enterContext(patch.object(engine, 'deployed_lock', return_value={'commit': self.plan['base_commit']}))
        self.enterContext(patch.object(freeze, 'download', return_value=release_bytes()))
        self.enterContext(patch.object(sync, 'resolve_source', return_value=source()))
        self.channel = {'version': source()['version'], 'sha256': source()['manifest_sha256']}
        self.enterContext(patch.object(sync, 'online_channel', return_value=(self.channel, '8'*64)))

    def detect(self):
        self.output.write_text('')
        with patch.object(sys, 'argv', ['sync_content.py', '--check-site', '--output', str(self.fixed)]):
            sync.main()
        outputs = dict(line.split('=', 1) for line in self.output.read_text().splitlines())
        self.assertEqual(outputs['changed'], 'true')
        self.key = outputs['stage_column_key']
        self.candidate = outputs['stage_candidate_key']
        self.audit_key = outputs['engine_block_receipt_key']
        self.output.write_text('')
        return self.key

    def preflight(self, hit):
        args = ['receipt.py', 'preflight-stage', '--key', self.key, '--candidate-key', self.candidate]
        with patch.object(sys, 'argv', args + (['--cache-hit'] if hit else [])):
            receipt.main()

    def first_failure(self):
        self.assertTrue(self.detect())
        with self.assertRaisesRegex(ValueError, '记录 220.*预期 3.*实际 5'):
            self.preflight(False)
        self.assertEqual(self.output.read_text(), 'recorded=true\n')
        self.env['GITHUB_RUN_ID'] = '102'

    def test_repeat_requires_exact_failure_and_links_first_attempt(self):
        self.first_failure()
        self.detect()
        self.preflight(True)
        self.assertEqual(self.output.read_text(), 'blocked=true\n')
        summary = self.summary.read_text()
        self.assertIn('未发布', summary)
        self.assertIn('记录 220', summary)
        self.assertIn('/test/web/actions/runs/101/attempts/1', summary)
        self.assertEqual(self.snapshot.call_count, 4)
        self.snapshot.assert_called_with(self.root/'local/engine-source-cache', self.plan['selected_commit'])

    def test_different_revision_fault_or_source_cannot_reuse_receipt(self):
        self.first_failure()
        first_key = self.key
        self.env['GITHUB_SHA'] = '4'*40
        self.assertNotEqual(self.detect(), first_key)
        with self.assertRaises(ValueError):
            self.preflight(True)
        self.env['GITHUB_SHA'] = '3'*40
        raw = b'id,name,linkTurnCounts\n221,other\n'
        self.snapshot.return_value = {receipt.STAGE_CSV: raw}
        self.plan['lock']['files'][receipt.STAGE_CSV] = receipt.digest(raw)
        self.assertNotEqual(self.detect(), first_key)
        with self.assertRaises(ValueError):
            self.preflight(True)
        self.assertFalse(self.summary.exists())

    def test_joint_update_binds_new_publication_without_enabling_audit_receipt(self):
        self.channel['sha256'] = '9'*64
        self.first_failure()
        self.assertEqual(self.audit_key, '')
        first_key = self.key
        self.assertEqual(self.detect(), first_key)
        self.preflight(True)
        self.assertEqual(self.output.read_text(), 'blocked=true\n')
        with patch.object(sync, 'resolve_source', return_value={**source(), 'manifest_sha256': 'b'*64}):
            self.assertNotEqual(self.detect(), first_key)
            self.assertEqual(self.audit_key, '')
            with self.assertRaises(ValueError):
                self.preflight(True)
            # 模拟新运行的空工作区：新资料首次失败，之后只复用新资料的收据。
            (self.root/receipt.STAGE_RECEIPT).unlink()
            with self.assertRaisesRegex(ValueError, '记录 220'):
                self.preflight(False)
            self.assertEqual(self.output.read_text(), 'recorded=true\n')
            self.env['GITHUB_RUN_ID'] = '103'
            new_key = self.key
            self.assertEqual(self.detect(), new_key)
            self.preflight(True)
            self.assertEqual(self.output.read_text(), 'blocked=true\n')
            self.assertIn('/actions/runs/102/attempts/1', self.summary.read_text())
            with patch.object(sync, 'online_channel', return_value=(self.channel, 'c'*64)):
                self.assertNotEqual(self.detect(), new_key)
                with self.assertRaises(ValueError):
                    self.preflight(True)
            with patch.object(freeze, 'download', side_effect=OSError('临时读取失败')):
                self.assertEqual(self.detect(), '')
                self.assertEqual(self.audit_key, '')
            with patch.object(tables, 'parse_csv', return_value=[]):
                self.assertEqual(self.detect(), '')
                self.assertEqual(self.audit_key, '')

    def test_recovery_manual_and_rerun_do_not_skip(self):
        self.first_failure()
        for event, attempt in [('workflow_dispatch', '1'), ('schedule', '2')]:
            with patch.dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_RUN_ATTEMPT=attempt):
                self.assertEqual(self.detect(), '')
                self.preflight(True)
                self.assertEqual(self.output.read_text(), '')
        with patch.object(tables, 'parse_csv', return_value=[]):
            self.assertEqual(self.detect(), '')
        self.assertFalse(self.summary.exists())

    def test_transport_corruption_and_untyped_errors_stay_failures(self):
        self.first_failure()
        self.detect()
        with patch.object(engine, 'cached_snapshot', side_effect=RuntimeError('读取失败')), self.assertRaises(RuntimeError):
            self.preflight(True)
        with patch.object(tables, 'parse_csv', side_effect=ValueError('引擎舞台 CSV 列数异常')), self.assertRaises(ValueError):
            self.preflight(True)
        with patch.object(engine, 'cached_snapshot', return_value={receipt.STAGE_CSV: b'other'}), self.assertRaisesRegex(ValueError, '来源锁'):
            self.preflight(True)
        self.assertEqual(self.output.read_text(), '')

    def test_receipt_damage_and_wrong_run_fail_closed(self):
        self.first_failure()
        self.detect()
        path = self.root/receipt.STAGE_RECEIPT
        prior = json.loads(path.read_bytes())
        for bad in ['{', json.dumps({**prior, 'run_id': '102'}),
                    json.dumps({**prior, 'failure': {**prior['failure'], 'actual': 7}})]:
            path.write_text(bad)
            with self.assertRaises(ValueError):
                self.preflight(True)
            self.assertEqual(self.output.read_text(), '')
