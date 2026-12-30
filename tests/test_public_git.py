"""在临时 Git 对象库中验证匿名取源，不请求公网或写入现有引用。"""
from contextlib import redirect_stderr
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import public_git as public


URL = 'https://example.invalid/private-argument.git'
CNB = 'https://cnb.cool/birdnest_333/gakumas-data.git'
ENGINE = 'https://github.com/gakumas-tools/gakumas-tools.git'
UNAVAILABLE = b"fatal: unable to access 'https://example.invalid/secret': The requested URL returned error: 503"


class PublicGitTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.parent = self.root/'attempts'
        self.origin = self.root/'source'
        self.origin.mkdir()
        public.git(self.origin, 'init', '--quiet')
        # 只造松散对象，不写索引、工作树文件或提交引用。
        def store(kind, raw):
            data = kind + b' ' + str(len(raw)).encode() + b'\0' + raw
            oid = hashlib.sha1(data).hexdigest()
            path = self.origin/'.git/objects'/oid[:2]/oid[2:]
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(zlib.compress(data))
            return oid

        self.blob = store(b'blob', b'hello\n')
        self.other = store(b'blob', b'unselected')
        tree = store(b'tree', b'100644 a\0' + bytes.fromhex(self.blob) + b'100644 b\0' + bytes.fromhex(self.other))
        who = b'Fixture <fixture@example.invalid> 1000000000 +0000\n'
        self.revision = store(b'commit', b'tree ' + tree.encode() + b'\nauthor ' + who + b'committer ' + who + b'\nfixture\n')
        with (self.origin/'.git/config').open('a') as config:
            config.write('[uploadpack]\n\tallowFilter = true\n\tallowAnySHA1InWant = true\n')
        self.network = []
        self.actions = []
        self.log = self.enterContext(redirect_stderr(io.StringIO()))
        # 只替换取源模块的时钟，避免把 subprocess 等待子进程的休眠计为网络退避。
        self.sleep = Mock()
        clock = SimpleNamespace(sleep=self.sleep, monotonic=time.monotonic)
        self.enterContext(patch.object(public, 'time', clock))
        self.popen = subprocess.Popen
        self.enterContext(patch.object(public.subprocess, 'Popen', side_effect=self.launch))

    def launch(self, cmd, **kwargs):
        env = kwargs['env']
        self.assertEqual(env['GIT_NO_LAZY_FETCH'], '1')
        self.assertEqual(env['GIT_NO_REPLACE_OBJECTS'], '1')
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['GIT_ASKPASS'], '/bin/false')
        self.assertIn('credential.helper=', cmd)
        if not any(arg in cmd for arg in ('fetch', 'ls-remote')):
            self.assertEqual(env['GIT_ALLOW_PROTOCOL'], '')
            return self.popen(cmd, **kwargs)
        self.assertEqual(env['GIT_ALLOW_PROTOCOL'], 'https')
        repository, = [arg for arg in cmd if arg in (URL, CNB, ENGINE)]
        self.network.append((kwargs['cwd'], cmd.copy()))
        action = self.actions.pop(0) if self.actions else None
        if isinstance(action, bytes):
            code = ("from pathlib import Path; import sys; Path('partial').touch(); "
                    f"sys.stderr.buffer.write({action!r}); sys.exit(128)")
            return self.popen([sys.executable, '-B', '-c', code], **kwargs)
        if isinstance(action, str):
            return self.popen([sys.executable, '-B', '-c', action], **kwargs)
        # 仅测试替身把公开地址替换成本次临时对象库，真实 Git 负责浅取、过滤和打包。
        cmd[cmd.index(repository)] = self.origin.as_uri()
        env['GIT_ALLOW_PROTOCOL'] = 'file'
        return self.popen(cmd, **kwargs)

    def fetch(self, blobs=None):
        return public.fetched(self.parent, URL, self.revision, blobs=blobs)

    def tearDown(self):
        if self.parent.exists():
            self.assertEqual(list(self.parent.iterdir()), [])
        self.assertNotIn('secret', self.log.getvalue())
        self.assertNotIn('private-argument', self.log.getvalue())
        self.assertNotIn('https://', self.log.getvalue())
        self.assertNotIn(self.revision[:12], self.log.getvalue())

    def test_retry_clock_is_private_to_public_git(self):
        self.assertIsNot(time.sleep, self.sleep)
        self.assertIs(public.time.monotonic, time.monotonic)
        with patch.object(public.time, 'monotonic', return_value=0) as now:
            self.assertIsNot(time.monotonic, now)
            self.assertEqual(public.time.monotonic(), 0)
        self.sleep.assert_not_called()

    def test_partial_write_is_removed_before_retry_and_consumer_is_not_retried(self):
        self.actions = [UNAVAILABLE]
        with self.assertRaisesRegex(RuntimeError, '消费端'):
            with self.fetch() as repo:
                self.assertFalse(self.network[0][0].exists())
                self.assertNotEqual(self.network[0][0], repo)
                self.assertFalse((repo/'partial').exists())
                self.assertEqual(public.git(repo, 'show', 'FETCH_HEAD:a'), b'hello\n')
                self.assertNotIn('--filter=blob:none', self.network[1][1])
                raise RuntimeError('消费端')
        self.assertEqual(len(self.network), 2)
        self.sleep.assert_called_once_with(2)

    def test_batch_failure_restarts_filtered_attempt_and_pack_roundtrip(self):
        self.actions = [None, UNAVAILABLE]
        def select(repo, revision):
            self.assertEqual(revision, self.revision)
            tree = public.git(repo, 'ls-tree', '-r', revision)
            self.assertIn(self.blob.encode(), tree)
            with self.assertRaises(RuntimeError):
                public.git(repo, 'cat-file', '-e', self.blob)
            return [self.blob, self.blob]

        with self.fetch(select) as repo:
            self.assertEqual(public.git(repo, 'show', 'FETCH_HEAD:a'), b'hello\n')
            with self.assertRaises(RuntimeError):
                public.git(repo, 'cat-file', '-e', self.other)
            pack = public.git(repo, 'pack-objects', '--stdout', input=(self.blob+'\n').encode())
            target = self.root/'target'
            target.mkdir()
            public.git(target, 'init', '--quiet')
            public.git(target, 'index-pack', '--stdin', input=pack)
            self.assertEqual(public.git(target, 'cat-file', 'blob', self.blob), b'hello\n')
        self.assertEqual(len(self.network), 4)
        for i in (0, 2):
            directory, args = self.network[i]
            self.assertIn('--depth=1', args)
            self.assertIn('--no-tags', args)
            self.assertIn('--filter=blob:none', args)
            self.assertEqual(args[-1], self.revision)
            self.assertEqual(directory, self.network[i+1][0])
            self.assertIn('--no-write-fetch-head', self.network[i+1][1])
            self.assertEqual(self.network[i+1][1].count(self.blob), 1)
        self.assertNotEqual(self.network[0][0], self.network[2][0])

    def test_permanent_and_mixed_failures_never_retry_or_disclose(self):
        for error in (b'Permission denied', b'SSL certificate problem', b'fatal: bad object',
                      b'unknown', b'The requested URL returned error: 403', b'Authentication failed'):
            with self.subTest(error=error):
                self.network.clear()
                self.actions = [UNAVAILABLE+b'\n'+error+b' secret']
                with self.assertRaisesRegex(RuntimeError, '不重试') as failure, self.fetch():
                    self.fail()
                self.assertNotIn('secret', str(failure.exception))
                self.assertNotIn(URL, str(failure.exception))
                self.assertEqual(len(self.network), 1)
        self.sleep.assert_not_called()

    def test_retry_exhaustion_and_ref_recovery(self):
        self.actions = [UNAVAILABLE] * 3
        with self.assertRaisesRegex(public.TransientExhausted, '次数耗尽') as failure, self.fetch():
            self.fail()
        self.assertEqual(failure.exception.source, 'other')
        self.assertEqual(len(set(path for path, _ in self.network)), 3)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(2,), (4,)])
        self.assertIn('HTTP 503', self.log.getvalue())
        self.actions = [b'Could not resolve host: example.invalid', "print('ok')"]
        self.assertEqual(public.git(self.root, 'ls-remote', URL, 'HEAD'), b'ok\n')

    def test_three_complete_ref_timeouts_are_classified_and_redacted(self):
        self.assertEqual((public.REF_BUDGET, public.REF_TIMEOUT, public.BACKOFF), (90, 25, (2, 4)))
        self.assertGreater(public.REF_BUDGET, 3*public.REF_TIMEOUT + sum(public.BACKOFF))
        self.actions = ['import time; time.sleep(10)'] * 3
        with patch.object(public, 'REF_TIMEOUT', 0.15), self.assertRaises(public.TransientExhausted) as error:
            public.git(self.root, 'ls-remote', CNB, 'refs/heads/private-argument')
        failure = error.exception
        self.assertEqual((failure.source, failure.operation, failure.attempts), ('cnb-content', 'ls-remote', 3))
        self.assertIs(type(failure.attempts), int)
        self.assertEqual(len(self.network), 3)
        self.assertEqual(self.log.getvalue().count('超时'), 3)
        self.assertIn('cnb-content ls-remote 第 3 次（时限 0.15 秒）', self.log.getvalue())
        self.assertIn('超时', failure.last_diagnostic)
        self.assertNotIn('private-argument', failure.last_diagnostic)
        self.assertNotIn('https://', str(failure))
        self.assertNotIn('private-argument', str(failure))
        self.assertFalse(list(self.root.glob('public-ref-*')))

    def test_three_batch_failures_report_network_operation_not_revision(self):
        self.actions = [None, UNAVAILABLE] * 3
        with self.assertRaises(public.TransientExhausted) as error, public.fetched(
                self.parent, ENGINE, self.revision, blobs=lambda *_: [self.blob]):
            self.fail()
        failure = error.exception
        self.assertEqual((failure.source, failure.operation, failure.attempts), ('github-engine', 'fetch', 3))
        self.assertIn('github-engine fetch（批量对象） 第 3 次', self.log.getvalue())
        self.assertEqual(len(self.network), 6)
        self.assertIn('HTTP 503', failure.last_diagnostic)
        for sensitive in (ENGINE, self.revision[:12], self.blob[:12], 'secret'):
            self.assertNotIn(sensitive, self.log.getvalue() + str(failure) + failure.last_diagnostic)

    def test_permanent_last_failure_or_mixed_diagnostics_cannot_be_classified(self):
        for last in (b'SSL certificate problem', b'Permission denied', b'unknown',
                     UNAVAILABLE+b'\nfatal: bad object', b'HTTP 503', b'fatal: early EOF'):
            with self.subTest(last=last):
                self.actions = [UNAVAILABLE, UNAVAILABLE, last]
                with self.assertRaises(RuntimeError) as error:
                    public.git(self.root, 'ls-remote', ENGINE, 'HEAD')
                self.assertIs(type(error.exception), RuntimeError)
                self.assertIn('不重试', str(error.exception))
                self.assertNotIn('secret', str(error.exception))

    def test_last_timeout_clipped_by_budget_is_not_transient_exhaustion(self):
        self.actions = [UNAVAILABLE, UNAVAILABLE, 'import time; time.sleep(10)']
        with patch.object(public, 'REF_BUDGET', 0.6), patch.object(public, 'BACKOFF', (0, 0)):
            with self.assertRaisesRegex(RuntimeError, '预算') as error:
                public.git(self.root, 'ls-remote', CNB, 'HEAD')
        self.assertIs(type(error.exception), RuntimeError)
        self.assertEqual(len(self.network), 3)

    def test_selection_time_is_not_a_third_network_failure(self):
        self.actions = [UNAVAILABLE, UNAVAILABLE, None]
        with patch.object(public.time, 'monotonic', return_value=0) as now:
            def select(repo, revision):
                now.return_value = public.FETCH_TIMEOUT + 1
                return [self.blob]
            with self.assertRaisesRegex(RuntimeError, '选择超时') as error, self.fetch(select):
                self.fail()
        self.assertIs(type(error.exception), RuntimeError)
        self.assertEqual(len(self.network), 3)

    def test_last_local_error_is_not_reclassified_by_message(self):
        def select(*args):
            raise RuntimeError('The requested URL returned error: 503')
        self.actions = [UNAVAILABLE, UNAVAILABLE, None]
        with self.assertRaises(RuntimeError) as error, self.fetch(select):
            self.fail()
        self.assertIs(type(error.exception), RuntimeError)
        self.assertEqual(len(self.network), 3)

    def test_only_recognized_transport_with_matching_tail_retries(self):
        rpc = b'error: RPC failed; curl 56 Recv failure: Connection reset by peer'
        for tail in (b'fatal: expected flush after ref listing', b'fatal: early EOF'):
            self.assertIsNotNone(public._network_failure(rpc+b'\n'+tail, False))
            self.assertIsNone(public._network_failure(tail, False))
            self.assertIsNone(public._network_failure(rpc+b'\n'+tail+b'\nfatal: bad object', False))

    def test_outer_deadline_cannot_be_extended_by_new_fetch(self):
        with self.assertRaisesRegex(RuntimeError, '预算'), public.fetched(
                self.parent, URL, self.revision, deadline=time.monotonic()-1):
            self.fail()
        self.assertFalse(self.network)

    def test_ref_deadline_and_local_timeout_cannot_extend_budget(self):
        self.actions = ['import time; time.sleep(10)']
        with patch.object(public, 'REF_BUDGET', 0.2), self.assertRaisesRegex(RuntimeError, '预算') as error:
            public.git(self.root, 'ls-remote', URL, 'HEAD')
        self.assertIs(type(error.exception), RuntimeError)
        self.assertEqual(len(self.network), 1)
        self.sleep.assert_not_called()
        self.network.clear()
        with patch.object(public, 'LOCAL_TIMEOUT', 0.0001), self.assertRaises(RuntimeError), self.fetch():
            self.fail()
        self.assertFalse(self.network)
        self.sleep.assert_not_called()

    def test_invalid_callback_and_wrong_head_never_retry(self):
        def fail(*args):
            raise RuntimeError('选择失败')
        for select in (fail, lambda *_: ['A'*40], lambda *_: ['--upload-pack'], lambda *_: [None]):
            self.network.clear()
            with self.assertRaises((RuntimeError, ValueError)), self.fetch(select):
                self.fail()
            self.assertEqual(len(self.network), 1)
        self.network.clear()
        other = self.revision
        self.revision = '1'*40
        self.actions = [f"import shutil;shutil.copytree({str(self.origin/'.git/objects')!r},'.git/objects',dirs_exist_ok=True);open('.git/FETCH_HEAD','w').write('{other}\\n')"]
        with self.assertRaisesRegex(RuntimeError, 'FETCH_HEAD'), self.fetch():
            self.fail()
        self.assertEqual(len(self.network), 1)
        self.sleep.assert_not_called()

    def test_budget_includes_init_selection_and_backoff(self):
        self.actions = [UNAVAILABLE]
        with patch.object(public, 'FETCH_BUDGET', 1), self.assertRaisesRegex(RuntimeError, '退避'), self.fetch():
            self.fail()
        self.sleep.assert_not_called()
        self.network.clear()
        with patch.object(public, 'FETCH_BUDGET', 0), self.assertRaisesRegex(RuntimeError, '预算'), self.fetch():
            self.fail()
        self.assertFalse(self.network)
        with patch.object(public, 'FETCH_BUDGET', 1), patch.object(public.time, 'monotonic', return_value=0) as now:
            def select(repo, revision):
                now.return_value = 2
                return [self.blob]
            with self.assertRaisesRegex(RuntimeError, '预算'), self.fetch(select):
                self.fail()
        self.assertEqual(len(self.network), 1)

    @unittest.skipUnless(sys.platform.startswith('linux'), '通过 /proc 核对进程组')
    def test_timeout_kills_process_group_and_retries(self):
        pids = self.root/'pids'
        self.actions = [f'''import os, sys, subprocess, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-B', '-c', 'import time;time.sleep(10)'])
Path({str(pids)!r}).write_text(str(os.getpid())+' '+str(child.pid))
Path('partial').touch()
time.sleep(10)
''']
        start = time.monotonic()
        with patch.object(public, 'FETCH_TIMEOUT', 0.5), self.fetch() as repo:
            self.assertFalse((repo/'partial').exists())
        self.assertLess(time.monotonic()-start, 5)
        parent, child = pids.read_text().split()
        self.assertFalse(Path('/proc', parent).exists())
        status = Path('/proc', child, 'stat')
        try:
            self.assertEqual(status.read_text().split()[2], 'Z')
        except FileNotFoundError:
            pass
        self.assertIn('超时', self.log.getvalue())
        self.assertEqual(len(self.network), 2)

    def test_unknown_commands_and_credentials_are_rejected(self):
        for args in (('push', URL), ('fetch', URL), ('ls-remote', 'https://user:secret@example.invalid/x', 'HEAD')):
            with self.assertRaises(ValueError) as failure:
                public.git(self.root, *args)
            self.assertNotIn('secret', str(failure.exception))
        self.assertFalse(self.network)
