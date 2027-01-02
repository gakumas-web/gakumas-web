"""验证站点元数据重试不会扩大 Git 暂缓或旧版回退范围。"""
from contextlib import nullcontext
from http.client import IncompleteRead
import json
from pathlib import Path
from ssl import SSLCertVerificationError, SSLEOFError
import sys
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import site_metadata as metadata
import sync_content
import update_contest_engine


SITE = 'https://example.invalid/'


def response(data=b'{}', remaining=0):
    return nullcontext(Mock(read=Mock(return_value=data), length=remaining))


class SiteMetadataTest(unittest.TestCase):
    def setUp(self):
        self.open = self.enterContext(patch.object(metadata, 'urlopen'))
        self.wait = self.enterContext(patch.object(metadata, 'sleep'))

    def test_channel_and_engine_retry_only_the_failed_read(self):
        self.open.side_effect = [
            URLError(SSLEOFError()), HTTPError(SITE, 503, '', {}, None),
            response(b'{"format":"gakumas-content-channel","schema_version":1}'),
            response(b'{}', 4), response(b'{"commit":"ok"}')]
        self.assertEqual(sync_content.online_channel(SITE)[0]['schema_version'], 1)
        self.assertEqual(update_contest_engine.deployed_lock(SITE), {'commit': 'ok'})
        self.assertEqual(self.wait.call_args_list, [call(2), call(4), call(2)])
        self.assertEqual([entry.args[0].full_url for entry in self.open.call_args_list],
                         [SITE+'content/channel.json']*3 + [SITE+'content/engine-source.json']*2)

    def test_exhaustion_is_not_git_deferral(self):
        self.open.side_effect = IncompleteRead(b'{')
        with self.assertRaises(IncompleteRead):
            sync_content.online_channel(SITE)
        self.assertEqual(self.open.call_count, 3)
        self.assertEqual(self.wait.call_args_list, [call(2), call(4)])

    def test_fail_closed_and_preserve_not_found(self):
        for item, expected in [
            (URLError(SSLCertVerificationError()), URLError),
            (HTTPError(SITE, 403, '', {}, None), RuntimeError),
            (HTTPError(SITE, 503, '', {'Retry-After': '90'}, None), RuntimeError),
            (response(b'{'), json.JSONDecodeError), (response(b' '*65537), ValueError),
        ]:
            with self.subTest(expected=expected):
                self.open.side_effect = [item]
                with self.assertRaises(expected):
                    sync_content.online_channel(SITE)
        self.open.side_effect = HTTPError(SITE, 404, '', {}, None)
        self.assertEqual(sync_content.online_channel(SITE), (None, ''))
        self.assertIsNone(update_contest_engine.deployed_lock(SITE))
        self.wait.assert_not_called()
