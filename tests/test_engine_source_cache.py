"""用真实 Git 对象验证取源缓存；测试不连接远端。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import update_contest_engine as engine


class EngineSourceCacheTest(unittest.TestCase):
    code = 'packages/gakumas-engine/index.js'

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cache = self.root/'local/engine-source-cache'
        self.repo = self.root/'repo'
        self.repo.mkdir()
        engine.git(self.repo, 'init', '--quiet')
        (self.repo/self.code).parent.mkdir(parents=True)
        (self.repo/'LICENSE').write_bytes(b'license')
        (self.repo/'unrelated.png').write_bytes(b'unrelated')
        self.first = self.revision(b'one')
        self.second = self.revision(b'two')
        self.fetch = self.enterContext(patch.object(engine, 'fetched', side_effect=self.fetched))
        self.lock = {'repository': 'gakumas-tools/gakumas-tools', 'commit': self.first,
                     'files': {self.code: engine.sha(b'one'), 'LICENSE': engine.sha(b'license')}}
        path = self.root/'source.json'
        path.write_text(json.dumps(self.lock))
        self.enterContext(patch.object(engine, 'LOCK', path))
        self.enterContext(patch.object(engine, 'ROOT', self.root))

    def revision(self, raw):
        (self.repo/self.code).write_bytes(raw)
        def fixture(*args):
            return subprocess.check_output(['git', '-c', 'user.name=fixture', '-c',
                                            'user.email=test@example.invalid', *args], cwd=self.repo,
                                           env={'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull,
                                                'GIT_CONFIG_NOSYSTEM': '1'}).decode().strip()
        fixture('add', '.')
        return fixture('commit-tree', fixture('write-tree'), '-m', 'fixture')

    @contextmanager
    def fetched(self, parent, repository, revision, *, blobs, deadline):
        self.assertEqual(repository, engine.REPOSITORY)
        selected = blobs(self.repo, revision)
        expected = {engine.git(self.repo, 'rev-parse', revision+':'+name).decode().strip()
                    for name in ['LICENSE', self.code]}
        self.assertEqual(set(selected), expected)
        yield self.repo

    def test_warm_cache_still_probes_head_and_revalidates_locks(self):
        with patch.object(engine, 'latest_commit', side_effect=[self.first, self.first, self.second,
                                                               RuntimeError('网络失败')]) as probe:
            cold = engine.inspect(previous=self.lock)
            self.assertEqual(cold['status'], 'unchanged')
            self.assertEqual(engine.inspect(previous=self.lock), cold)
            self.assertEqual(self.fetch.call_count, 1)
            changed = engine.inspect(previous=self.lock)
            self.assertEqual(changed['selected_commit'], self.second)
            self.assertEqual(changed['changes']['modified'], [self.code])
            with self.assertRaisesRegex(RuntimeError, '网络失败'):
                engine.inspect(previous=self.lock)
            self.assertEqual(probe.call_count, 4)
        with self.assertRaisesRegex(ValueError, '线上引擎来源哈希不一致'):
            engine.inspect(self.second, {**self.lock, 'commit': self.second})
        self.assertEqual(self.fetch.call_count, 2)

    def test_corrupt_and_wrong_commit_pack_require_exact_refetch(self):
        engine.snapshot(self.cache, self.first)
        engine.snapshot(self.cache, self.second)
        packs = self.cache/'packs'
        target = packs/(self.second+'.pack')
        for invalid in [target.read_bytes()[:-2], (packs/(self.first+'.pack')).read_bytes()]:
            target.write_bytes(invalid)
            self.assertEqual(engine.snapshot(self.cache, self.second)[self.code], b'two')
            self.assertEqual(self.fetch.call_args.args[-1], self.second)
        self.assertEqual(self.fetch.call_count, 4)
        target.write_bytes(b'broken')
        self.fetch.side_effect = RuntimeError('取源耗尽')
        with self.assertRaisesRegex(RuntimeError, '取源耗尽'):
            engine.snapshot(self.cache, self.second)
        self.assertEqual(target.read_bytes(), b'broken')

    def test_bad_new_pack_is_never_published(self):
        original = engine.git

        def broken(root, *args, **kwargs):
            if args[0] == 'pack-objects':
                return b'partial'
            return original(root, *args, **kwargs)

        with patch.object(engine, 'git', side_effect=broken), self.assertRaises(RuntimeError):
            engine.snapshot(self.cache, self.first)
        self.assertEqual(list(self.cache.rglob('*.pack')), [])
        self.assertEqual(self.fetch.call_count, 1)

    def test_invalid_commit_or_head_is_not_a_cache_key(self):
        for value in [b'', b'not-a-commit HEAD', b'1'*40+b' branch', b'1'*40+b' HEAD\nextra']:
            with patch.object(engine, 'git', return_value=value), self.assertRaises(ValueError):
                engine.latest_commit()
        with self.assertRaises(ValueError):
            engine.snapshot(self.cache, '../not-a-commit')
        self.fetch.assert_not_called()
