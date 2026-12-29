"""验证公开资料引用边界、同版本不同身份和发布前的新旧引用核对。"""
from http.client import IncompleteRead
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from contest_baseline_contract import HASH_FIELDS, baseline_fingerprint
import contest_engine_block_receipt as receipt
import freeze_contest_baseline as freeze
import sync_content as sync
import update_contest_engine as engine


def source():
    version='data-one'
    return {'format':'gakumas-content-publication','schema_version':1,'version':version,
            'bundle_url':'https://cnb.cool/birdnest_333/gakumas-data/-/releases/download/content-'+version+'/gakumas-content-'+version+'.json.gz',
            'bytes':100,'sha256':'1'*64,'manifest_sha256':'2'*64,'data_commit':'3'*40,
            'asset_commit':'4'*40,'assets_version':'images-one','assets_sha256':'5'*64,'master_revision':'6'*64}


class ContentSyncTest(unittest.TestCase):
    def test_version_url_size_and_all_fixed_identities_are_required(self):
        self.assertEqual(sync.validate_source(source()),source())
        for field,value in [('bundle_url','https://other.example.invalid/payload'),('bytes',True),('bytes',0),('sha256','1'),('data_commit','main'),('version','../other'),('assets_version',''),('manifest_sha256',''),('schema_version',True)]:
            with self.subTest(field=field),self.assertRaises(ValueError):sync.validate_source({**source(),field:value})

    def test_same_version_with_different_manifest_requires_update(self):
        candidate=source()
        self.assertTrue(sync.same_release(candidate,{'version':candidate['version'],'sha256':candidate['manifest_sha256']}))
        self.assertFalse(sync.same_release(candidate,{'version':candidate['version'],'sha256':'7'*64}))
        self.assertFalse(sync.same_release(candidate,None))

    def test_missing_publication_does_not_invent_a_new_version(self):
        with patch.object(sync,'git',return_value=b'') as git:
            self.assertIsNone(sync.resolve_source())
            self.assertEqual(git.call_count,1)

    def test_resolution_uses_one_frozen_json_snapshot(self):
        with patch.object(sync,'git',side_effect=[b'1'*40+b' refs/heads/content-channel',json.dumps(source()).encode()]) as git, \
                patch.object(sync,'fetched',return_value=nullcontext(ROOT)) as fetch:
            self.assertEqual(sync.resolve_source(),source())
            fetch.assert_called_once_with(ROOT/'local',sync.REPOSITORY,'1'*40)
            self.assertEqual(git.call_args.args[-1],'FETCH_HEAD:pages-source.json')

    def test_malformed_or_ambiguous_channel_is_not_bootstrap(self):
        for result in [b'wrong refs/heads/content-channel',b'1'*40+b' refs/heads/other',b'1'*40+b' refs/heads/content-channel\nextra']:
            with patch.object(sync,'git',return_value=result),patch.object(sync,'fetched') as fetch:
                with self.assertRaisesRegex(ValueError,'提交身份'):sync.resolve_source()
                fetch.assert_not_called()

    def test_new_reference_rejects_a_stale_deployment(self):
        with TemporaryDirectory() as temporary:
            path=Path(temporary)/'source.json';path.write_text(json.dumps(source()))
            for current,valid in [(source(),True),({**source(),'manifest_sha256':'7'*64},False),(None,False)]:
                with patch.object(sys,'argv',['sync_content.py','--verify-current',str(path)]),patch.object(sync,'resolve_source',return_value=current):
                    if valid:sync.main()
                    else:
                        with self.assertRaises(ValueError):sync.main()

    def test_unchanged_deployed_content_does_not_trigger_build(self):
        with TemporaryDirectory() as temporary:
            path=Path(temporary)/'source.json';outputs=Path(temporary)/'outputs'
            candidate=source();channel={'version':candidate['version'],'sha256':candidate['manifest_sha256']}
            with patch.object(sys,'argv',['sync_content.py','--output',str(path),'--check-site']),patch.object(sync,'resolve_source',return_value=candidate),patch.object(sync,'online_channel',return_value=(channel,'8'*64)),patch.object(engine,'inspect',return_value={'selected_commit':'1'*40}),patch.object(engine,'deployed_lock',return_value={'commit':'1'*40}),patch.dict(os.environ,{'GITHUB_OUTPUT':str(outputs)}):
                sync.main()
            self.assertIn('changed=false',outputs.read_text());self.assertEqual(json.loads(path.read_text()),candidate)

    def test_engine_only_update_also_triggers_build_with_frozen_plan(self):
        with TemporaryDirectory() as temporary:
            path=Path(temporary)/'source.json';outputs=Path(temporary)/'outputs';candidate=source()
            channel={'version':candidate['version'],'sha256':candidate['manifest_sha256']}
            plan=engine_plan(); previous={'commit':plan['base_commit']}
            launch={'GITHUB_OUTPUT':str(outputs),'GITHUB_EVENT_NAME':'schedule','GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':'3'*40}
            with patch.object(sys,'argv',['sync_content.py','--output',str(path),'--check-site']),patch.object(sync,'resolve_source',return_value=candidate),patch.object(sync,'online_channel',return_value=(channel,'8'*64)),patch.object(engine,'inspect',return_value=plan),patch.object(engine,'deployed_lock',return_value=previous),patch.object(freeze,'download',return_value=release_bytes()),patch.dict(os.environ,launch):
                sync.main()
            key=receipt.receipt_key(candidate,plan,previous['commit'],receipt.digest(release_bytes()),'8'*64,launch['GITHUB_SHA'])
            self.assertTrue(key)
            self.assertIn('changed=true',outputs.read_text())
            self.assertIn(f'engine_block_receipt_key={key}\n',outputs.read_text())
            self.assertEqual(json.loads((path.parent/'engine-update.json').read_text()),plan)

    def test_content_changes_and_missing_deployed_engine_do_not_request_receipts(self):
        with TemporaryDirectory() as temporary:
            path=Path(temporary)/'source.json';outputs=Path(temporary)/'outputs';candidate=source()
            channel={'version':candidate['version'],'sha256':candidate['manifest_sha256']}
            for online, previous in (({**channel,'sha256':'a'*64},{'commit':'1'*40}),(channel,None)):
                with self.subTest(online=online, previous=previous):
                    outputs.write_text('')
                    with patch.object(sys,'argv',['sync_content.py','--output',str(path),'--check-site']),patch.object(sync,'resolve_source',return_value=candidate),patch.object(sync,'online_channel',return_value=(online,'8'*64)),patch.object(engine,'inspect',return_value=engine_plan()),patch.object(engine,'deployed_lock',return_value=previous),patch.object(freeze,'download') as download,patch.dict(os.environ,{'GITHUB_OUTPUT':str(outputs),'GITHUB_EVENT_NAME':'schedule','GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':'3'*40}):
                        sync.main()
                    download.assert_not_called()
                    self.assertIn('changed=true\n',outputs.read_text())
                    self.assertIn('engine_block_receipt_key=\n',outputs.read_text())

    def test_manual_rerun_and_release_read_failure_keep_normal_build(self):
        cases = [('workflow_dispatch','1',URLError('temporary')),('schedule','2',URLError('temporary')),
                 ('schedule','1',URLError('temporary')),('schedule','1',IncompleteRead(b'{',1))]
        for event,attempt,error in cases:
            with self.subTest(event=event,attempt=attempt,error=error),patch.dict(os.environ,{'GITHUB_EVENT_NAME':event,'GITHUB_RUN_ATTEMPT':attempt,'GITHUB_SHA':'3'*40}),patch.object(freeze,'download',side_effect=error) as download:
                self.assertEqual(sync.online_receipt_key('https://web.example/',source(),engine_plan(),{'commit':'1'*40},'8'*64),'')
                self.assertEqual(download.call_count,int(event=='schedule' and attempt=='1'))


def engine_plan():
    return {'status':'candidate','base_commit':'1'*40,'selected_commit':'2'*40,'candidate_commit':'2'*40,
            'lock':{'commit':'2'*40,'files':{'file.json':'7'*64}}}


def release_bytes(commit='3'*40):
    return receipt.canonical({'format':1,'project':'gakumas-web','source_commit':commit,
                              'content_channel':'./content/channel.json'})


class EngineBlockReceiptTest(unittest.TestCase):
    failed = 'contest:pvp_rate_config-100:0'
    passed = 'contest:pvp_rate_config-100:1'
    pending = 'contest:pvp_rate_config-100:2'
    web_commit = '3'*40

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = engine_plan()
        self.source = source()
        parts = {name:{'sha256':str(index)*64,'bytes':10,'revision':str(index)*64}
                 for index,name in enumerate(('catalog','effects','abilities','progression','achievements','assets-index'),1)}
        manifest = {'format':'gakumas-content','schema_version':1,'version':self.source['version'],
                    'master_revision':'6'*64,'min_web_version':'0.5.0',
                    'files':{name+'.json':row for name,row in parts.items()}}
        manifest_path = 'releases/' + self.source['version'] + '/manifest.json'
        self.source['manifest_sha256'] = self.write('dist/content/'+manifest_path,manifest)
        channel = {'version':self.source['version'],'sha256':self.source['manifest_sha256'],'manifest':manifest_path}
        self.write('dist/content/channel.json',channel)
        self.release_sha = self.write('dist/release.json',json.loads(release_bytes(self.web_commit)))
        self.write('dist/content/publication.json',self.source)
        self.write('local/content-source/pages-source.json',self.source)
        self.write('local/content-source/engine-update.json',self.plan)
        self.write('local/engine-update/candidate/tools/contest-engine-source.json',self.plan['lock'])
        self.report = {'state':'blocked','updated':False,'applied':False,'failedStep':'audit','exitCode':1,'plan':self.plan}
        self.write('local/engine-update/report.json',self.report)
        self.baseline = {**dict.fromkeys(HASH_FIELDS,'9'*64),'format':'gakumas-contest-deployed-baseline','schema_version':1,
                         'state':'ready','site_url':'https://web.example/','engine_commit':self.plan['base_commit'],
                         'release_sha256':self.release_sha,'content_manifest_sha256':self.source['manifest_sha256'],
                         'readyStageIds':[self.failed,self.passed]}
        self.baseline['fingerprint'] = baseline_fingerprint(self.baseline)
        baseline_sha = self.write('local/contest-baseline/baseline.json',self.baseline)
        self.key = self.key_for()
        self.audit = {'format':1,'state':'blocked','candidatePoolChecked':True,'deployedBaseline':self.baseline,
                      'baseline_snapshot_sha256':baseline_sha,'baselineReadyStageIds':self.baseline['readyStageIds'],
                      'engine':{'commit':self.plan['selected_commit']},'contentVersion':self.source['version'],
                      'packages':{name:{'sha256':parts[name]['sha256']} for name in receipt.PACKAGES},
                      'expectedStageIds':[self.failed,self.passed,self.pending],
                      'stageChecks':[{'id':self.failed,'supported':False,'reason':'unsupported_stage'},
                                     {'id':self.passed,'supported':True}],
                      'pendingStages':[{'id':self.pending,'reasons':['missing_engine_stage']}],
                      'quarantinedCards':[],
                      'summary':{'total':2178,'supported':2178,'unsupported':0,'newUnsupported':0,'stageFailures':1,'quarantined':0},
                      'unsupported':[],'newUnsupported':[]}
        self.write('local/engine-update/audit.json',self.audit)

    def write(self, relative, value):
        path = self.root/relative
        path.parent.mkdir(parents=True,exist_ok=True)
        raw = receipt.canonical(value) + b'\n'
        path.write_bytes(raw)
        return receipt.digest(raw)

    def key_for(self, *, source=None, plan=None, release_sha=None, channel_sha=None, web_commit=None):
        return receipt.receipt_key(source or self.source,plan or self.plan,self.baseline['engine_commit'],
                                   release_sha or self.baseline['release_sha256'],channel_sha or self.baseline['channel_sha256'],
                                   web_commit or self.web_commit)

    def test_receipt_binds_candidate_release_and_program(self):
        changes = ({'source':{**self.source,'sha256':'b'*64}}, {'release_sha':'b'*64}, {'channel_sha':'b'*64},
                   {'web_commit':'b'*40}, {'plan':{**self.plan,'lock':{**self.plan['lock'],'files':{}}}},
                   {'plan':{**self.plan,'selected_commit':'b'*40,'candidate_commit':'b'*40,'lock':{'commit':'b'*40}}})
        for change in changes:
            with self.subTest(change=change):
                key = self.key_for(**change)
                self.assertTrue(key)
                self.assertNotEqual(key,self.key)
                self.assertIsNone(receipt.record_receipt(self.root,key,self.web_commit,'736'))

    def test_only_the_complete_ready_stage_regression_produces_a_receipt(self):
        blocked = receipt.record_receipt(self.root,self.key,self.web_commit,'736')
        self.assertEqual(blocked,{'key':self.key,'run_id':'736','stage_ids':[self.failed]})
        path = self.root/receipt.RECEIPT
        self.assertEqual(receipt.restored_receipt(path,self.key),blocked)
        self.assertIsNone(receipt.restored_receipt(path,self.key_for(web_commit='b'*40)))
        self.write(receipt.RECEIPT,{**blocked,'stage_ids':['invalid']})
        self.assertIsNone(receipt.restored_receipt(path,self.key))

    def test_other_audit_outcomes_and_mismatched_evidence_do_not_produce_a_receipt(self):
        cases = {'state':'partial','candidatePoolChecked':False,'baseline_snapshot_sha256':'b'*64,
                 'engine':{'commit':'b'*40},'contentVersion':'other','packages':{},'newUnsupported':[{'key':'new'}],
                 'expectedStageIds':[self.failed,self.passed],
                 'stageChecks':[self.audit['stageChecks'][0],{'id':self.passed,'supported':False,'reason':'backend_failure'}]}
        for name,value in cases.items():
            with self.subTest(name=name):
                self.write('local/engine-update/audit.json',{**self.audit,name:value})
                self.assertIsNone(receipt.record_receipt(self.root,self.key,self.web_commit,'736'))
        self.write('local/engine-update/audit.json',self.audit)
        for step in ('build','regressions','baseline'):
            with self.subTest(step=step):
                self.write('local/engine-update/report.json',{**self.report,'failedStep':step})
                self.assertIsNone(receipt.record_receipt(self.root,self.key,self.web_commit,'736'))
        self.assertFalse((self.root/receipt.RECEIPT).exists())

    def test_unsupported_stage_outside_the_ready_baseline_is_not_cached(self):
        stage_checks = [*self.audit['stageChecks'],
                        {'id':self.pending,'supported':False,'reason':'unsupported_stage'}]
        audit = {**self.audit,'stageChecks':stage_checks,'pendingStages':[],
                 'summary':{**self.audit['summary'],'stageFailures':2}}
        self.write('local/engine-update/audit.json',audit)
        self.assertIsNone(receipt.record_receipt(self.root,self.key,self.web_commit,'736'))

    def test_skip_reports_original_audit_and_is_limited_to_first_scheduled_attempt(self):
        receipt.record_receipt(self.root,self.key,self.web_commit,'736')
        for event,attempt,skips in (('workflow_dispatch','1',False),('schedule','2',False),('schedule','1',True)):
            outputs,summary = self.root/'outputs',self.root/'summary'
            environment = {'GITHUB_OUTPUT':str(outputs),'GITHUB_STEP_SUMMARY':str(summary),'GITHUB_EVENT_NAME':event,
                           'GITHUB_RUN_ATTEMPT':attempt,'GITHUB_SERVER_URL':'https://github.com','GITHUB_REPOSITORY':'org/web'}
            with self.subTest(event=event,attempt=attempt),patch.dict(os.environ,environment),patch.object(receipt,'ROOT',self.root),patch.object(sys,'argv',['receipt.py','check','--key',self.key]):
                receipt.main()
            self.assertEqual(outputs.exists(),skips)
            self.assertEqual(summary.exists(),skips)
        self.assertIn('blocked=true\n',outputs.read_text())
        self.assertIn('https://github.com/org/web/actions/runs/736/attempts/1',summary.read_text())
        self.assertIn(self.failed,summary.read_text())


if __name__=='__main__':unittest.main()
