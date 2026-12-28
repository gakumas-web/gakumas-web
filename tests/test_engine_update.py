"""验证上游记录和引擎代码进入隔离候选，完整验证失败时不得应用。"""
import copy
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from update_contest_engine import assess,sha,verify_evidence
import update_contest_engine as engine
from contest_baseline_contract import HASH_FIELDS,baseline_fingerprint


class EngineUpdateTest(unittest.TestCase):
    def setUp(self):
        self.name='packages/gakumas-data/json/skill_cards.json'
        self.code='packages/gakumas-engine/engine/CardManager/index.js'
        self.before={self.name:json.dumps([{'id':1,'score':10}]).encode(),self.code:b'export const engine=1;'}
        self.lock={'repository':'gakumas-tools/gakumas-tools','commit':'1'*40,'files':{name:sha(raw) for name,raw in self.before.items()}}

    def test_record_additions_and_corrections_are_unvalidated_candidates(self):
        for rows in [[{'id':1,'score':10},{'id':2,'score':20}],[{'id':1,'score':11}],[]]:
            after={**self.before,self.name:json.dumps(rows).encode()}
            result=assess(self.lock,self.before,after,'2'*40)
            self.assertEqual(result['status'],'candidate');self.assertEqual(result['selected_commit'],'2'*40)
            self.assertEqual(result['changes']['modified'],[self.name])
            self.assertEqual(result['lock']['files'],{name:sha(raw) for name,raw in after.items()})

    def test_engine_code_runtime_file_set_and_other_tables_are_candidates(self):
        for after in [{**self.before,self.code:b'changed'},
                      {**self.before,'packages/gakumas-engine/new.js':b'new'},
                      {self.name:self.before[self.name]},
                      {**self.before,'packages/gakumas-data/json/customizations.json':b'[{"id":1}]'}]:
            result=assess(self.lock,self.before,after,'2'*40)
            self.assertEqual(result['status'],'candidate');self.assertEqual(result['selected_commit'],'2'*40)
            self.assertTrue(any(result['changes'].values()))

    def test_csv_records_are_hashed_candidates_and_reject_duplicate_or_noninteger_ids(self):
        for name in engine.RECORD_TABLES:
            csv_name=name.replace('/json/','/csv/').removesuffix('.json')+'.csv'
            raw=b'id,name,upgraded\r\n1,one,FALSE\r\n2,two,TRUE\r\n'
            result=assess(self.lock,self.before,{**self.before,csv_name:raw},'2'*40)
            self.assertEqual(result['status'],'candidate')
            self.assertEqual(result['lock']['files'][csv_name],sha(raw))
            for rows in ['1,one\n1,two\n','TRUE,one\n','1.5,one\n',',one\n']:
                with self.subTest(table=csv_name,rows=rows),self.assertRaisesRegex(ValueError,'引擎记录 ID 无效或重复'):
                    assess(self.lock,self.before,{**self.before,csv_name:('id,name\n'+rows).encode()},'2'*40)

    def test_snapshot_keeps_historical_json_lock_and_includes_csv_after_migration(self):
        csv_name=self.name.replace('/json/','/csv/').removesuffix('.json')+'.csv'
        for legacy in [True,False]:
            files={self.code:b'code',csv_name:b'id,name\n1,one\n'}
            if legacy:files[self.name]=self.before[self.name]
            def git(root,*args):
                if args[0]=='ls-tree':return '\n'.join('100644 blob '+'0'*40+'\t'+name for name in files).encode()
                if args[0]=='show':return files[args[1].split(':',1)[1]]
                return b''
            with TemporaryDirectory() as temporary,patch.object(engine,'git',side_effect=git),patch.object(engine.subprocess,'run',return_value=subprocess.CompletedProcess([],0)):
                result=engine.snapshot(temporary,'1'*40)
            expected={name:raw for name,raw in files.items() if not legacy or name!=csv_name}
            self.assertEqual(result,expected)

    def test_license_change_addition_and_removal_require_explicit_maintenance(self):
        licensed={**self.before,'LICENSE':b'BSD-3-Clause'}
        lock={**self.lock,'files':{name:sha(raw) for name,raw in licensed.items()}}
        for before,base,after in [(licensed,lock,{**licensed,'LICENSE':b'other license'}),
                                  (licensed,lock,self.before),
                                  (self.before,self.lock,licensed)]:
            with self.subTest(files=list(after)),self.assertRaisesRegex(ValueError,'引擎许可证发生变化'):
                assess(base,before,after,'2'*40)
        self.assertEqual(assess(lock,licensed,{**licensed,self.code:b'fixed code'},'2'*40)['status'],'candidate')

    def test_id_tables_reject_invalid_structure_and_duplicate_ids(self):
        for name in engine.RECORD_TABLES:
            for rows in [{},[1],[{}],[{'id':True}],[{'id':'1'}],[{'id':1.0}],[{'id':1},{'id':1,'score':20}]]:
                with self.subTest(table=name,rows=rows),self.assertRaises(ValueError):
                    assess(self.lock,self.before,{**self.before,name:json.dumps(rows).encode()},'2'*40)
            before={**self.before,name:json.dumps([{'id':1,'score':10},{'id':2,'score':20}]).encode()}
            lock={**self.lock,'files':{key:sha(raw) for key,raw in before.items()}}
            rows=[{'id':2,'score':21},{'id':1,'score':11},{'id':3,'score':30}]
            result=assess(lock,before,{**before,name:json.dumps(rows).encode()},'2'*40)
            self.assertEqual(result['status'],'candidate')

    def test_unchanged_runtime_keeps_current_identity(self):
        result=assess(self.lock,self.before,self.before,'2'*40)
        self.assertEqual(result['status'],'unchanged');self.assertEqual(result['selected_commit'],self.lock['commit'])
        self.assertEqual(result['lock'],self.lock)

    def test_changed_baseline_is_rejected_before_classification(self):
        with self.assertRaises(ValueError):assess(self.lock,{**self.before,self.name:b'[]'},self.before,'2'*40)

    def test_verified_online_record_and_code_changes_become_next_baseline(self):
        previous_files={**self.before,self.name:b'[{"id":1,"score":11},{"id":2,"score":20}]',self.code:b'fixed code'}
        previous={**self.lock,'commit':'2'*40,'files':{name:sha(raw) for name,raw in previous_files.items()}}
        latest={**previous_files,self.code:b'later code'}
        with TemporaryDirectory() as temporary:
            root=Path(temporary);lock=root/'lock.json';lock.write_text(json.dumps(self.lock))
            with patch.object(engine,'ROOT',root),patch.object(engine,'LOCK',lock),patch.object(engine,'snapshot',side_effect=[self.before,previous_files,latest]):
                result=engine.inspect('3'*40,previous)
            self.assertEqual(result['status'],'candidate');self.assertEqual(result['selected_commit'],'3'*40)
            self.assertEqual(result['base_commit'],previous['commit']);self.assertEqual(result['previous_lock'],previous)
            self.assertEqual(result['repository_base_commit'],self.lock['commit'])

    def test_online_source_hash_is_verified_even_at_repository_commit(self):
        for commit in [self.lock['commit'],'2'*40]:
            previous={**self.lock,'commit':commit,'files':{self.name:'0'*64}}
            with TemporaryDirectory() as temporary:
                root=Path(temporary);lock=root/'lock.json';lock.write_text(json.dumps(self.lock))
                with patch.object(engine,'ROOT',root),patch.object(engine,'LOCK',lock),patch.object(engine,'snapshot',return_value=self.before),self.assertRaisesRegex(ValueError,'线上引擎来源哈希不一致'):
                    engine.inspect('3'*40,previous)

    def test_source_baseline_is_verified_before_accepting_online_version(self):
        previous={**self.lock,'commit':'2'*40}
        with TemporaryDirectory() as temporary:
            root=Path(temporary);lock=root/'lock.json';lock.write_text(json.dumps(self.lock))
            with patch.object(engine,'ROOT',root),patch.object(engine,'LOCK',lock),patch.object(engine,'snapshot',return_value={**self.before,self.name:b'[]'}),self.assertRaisesRegex(ValueError,'已固定引擎与来源锁不一致'):
                engine.inspect('3'*40,previous)

    def update_fixture(self,root,*,engine_changed=True,content_changed=True):
        for directory in ['domain','application','locales','tests','tools','resources']:(root/directory).mkdir()
        for name in engine.OUTPUTS:
            (root/name).write_text('{}' if name.endswith('.json') else 'original')
        for name in ['resources.mjs','image-config.mjs','i18n.mjs','tools/build_contest_engine.py','tools/contest_engine_tables.py','tools/contest_status_effects.py']:(root/name).write_text('')
        effects=root/'effects.json';effects.write_text('{"revision":"new-content"}')
        source={'commit':self.lock['commit'],'effectsSha256':'old-content' if content_changed else sha(effects.read_bytes())}
        (root/'domain/contest-engine-map.mjs').write_text('export const contestEngineMap='+json.dumps({'source':source})+';')
        after={**self.before,self.code:b'fixed code'} if engine_changed else self.before
        plan={**assess(self.lock,self.before,after,'2'*40),'repository_base_commit':self.lock['commit'],'previous_lock':None}
        baseline={'format':'gakumas-contest-deployed-baseline','schema_version':1,'state':'ready','site_url':'https://example.invalid/','engine_commit':self.lock['commit'],'readyStageIds':['contest:pvp_rate_config-53:0'],**{key:'a'*64 for key in HASH_FIELDS}}
        baseline['fingerprint']=baseline_fingerprint(baseline);(root/'baseline.json').write_text(json.dumps(baseline))
        return effects,after,plan

    def update_patches(self,stack,root,effects,after,plan):
        # 这些用例模拟外部命令，保留生产入口对构建和审计回执的交叉核验。
        engine.write(root/'output/build.json',{'quarantinedCards':[]})
        engine.write(root/'output/audit.json',{'state':'passed','candidatePoolChecked':True,
            'quarantinedCards':[],'unsupported':[],'newUnsupported':[],
            'summary':{'total':1,'supported':1,'unsupported':0,'quarantined':0,'newUnsupported':0,'stageFailures':0}})
        stack.enter_context(patch.object(engine,'ROOT',root))
        stack.enter_context(patch.object(engine,'site_content',return_value=({'upstream_commit':'4'*40},effects)))
        stack.enter_context(patch.object(engine,'inspect',return_value=plan))
        stack.enter_context(patch.object(engine,'snapshot',return_value=after))
        stack.enter_context(patch.object(engine,'prepare_evidence',side_effect=lambda evidence,*args:evidence))

    def test_any_validation_failure_prevents_applying_all_outputs(self):
        # 外部构建、Node 回归和审计各自失败时，生产更新入口均不得写回产物。
        for failure in range(3):
            with self.subTest(failure=failure),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root)
                original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
                self.update_patches(stack,root,effects,after,plan);calls=[]
                def run(command,**kwargs):
                    calls.append(command)
                    if len(calls)==1:
                        for name in engine.OUTPUTS:(root/'output/candidate'/name).write_text('candidate')
                    if len(calls)==failure+1:raise subprocess.CalledProcessError(1,command)
                stack.enter_context(patch.object(engine.subprocess,'run',side_effect=run))
                with self.assertRaises(subprocess.CalledProcessError):engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                self.assertEqual(len(calls),failure+1)
                self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)
                report=json.loads((root/'output/report.json').read_text())
                self.assertEqual(report['state'],'blocked');self.assertFalse(report['updated']);self.assertFalse(report['applied'])
                self.assertEqual(report['failedStep'],['build','regressions','audit'][failure]);self.assertEqual(report['exitCode'],1)
                self.assertEqual(report['plan'],plan)
                previous=(root/'output/report.json').read_bytes()
                with self.assertRaisesRegex(ValueError,'候选目录已存在'):engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                self.assertEqual((root/'output/report.json').read_bytes(),previous)

    def test_code_only_and_content_only_updates_run_every_validation_before_apply(self):
        for engine_changed,content_changed in [(True,False),(False,True)]:
            with self.subTest(engine_changed=engine_changed),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root,engine_changed=engine_changed,content_changed=content_changed)
                original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
                self.update_patches(stack,root,effects,after,plan);calls=[]
                def run(command,**kwargs):
                    self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)
                    calls.append(command)
                    if len(calls)==1:(root/'output/candidate/domain/upstream-contest-engine.mjs').write_text('built engine')
                    if len(calls)==2:self.assertEqual(kwargs['env']['GAKUMAS_CONTEST_TEST_EFFECTS'],str(effects.resolve()))
                stack.enter_context(patch.object(engine.subprocess,'run',side_effect=run))
                report=engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                self.assertEqual(len(calls),3);self.assertIn('--source',calls[0]);self.assertIn('--test',calls[1]);self.assertIn('--baseline',calls[2]);self.assertIn('--baseline-snapshot',calls[2]);self.assertNotIn('--baseline-program',calls[2])
                self.assertEqual(calls[2][calls[2].index('--baseline')+1],str(root/'tools/contest-engine-compatibility-baseline.json'))
                self.assertTrue(report['updated']);self.assertTrue(report['applied'])
                self.assertEqual((root/'domain/upstream-contest-engine.mjs').read_text(),'built engine')

    def test_apply_copy_failure_restores_outputs_and_preserves_verified_backups(self):
        for restore_failure in (False,True):
            with self.subTest(restore_failure=restore_failure),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root)
                original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
                self.update_patches(stack,root,effects,after,plan);calls=[]
                def run(command,**kwargs):
                    calls.append(command)
                    if len(calls)==1:
                        for name in engine.OUTPUTS:(root/'output/candidate'/name).write_text('candidate')
                stack.enter_context(patch.object(engine.subprocess,'run',side_effect=run))
                real_copy=engine.shutil.copyfile;attempted=[]
                def copy(source,destination,**kwargs):
                    source,destination=Path(source),Path(destination)
                    if source.is_relative_to(root/'output/candidate') and destination in [root/name for name in engine.OUTPUTS]:
                        attempted.append(str(destination.relative_to(root)))
                        if len(attempted)==2:
                            destination.write_text('partial')
                            raise OSError('synthetic apply failure')
                    if restore_failure and attempted and source==root/'output/apply-backup'/attempted[0]:
                        raise OSError('synthetic restore failure')
                    return real_copy(source,destination,**kwargs)
                stack.enter_context(patch.object(engine.shutil,'copyfile',side_effect=copy))
                with self.assertRaisesRegex(OSError,'synthetic apply failure'):
                    engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                self.assertEqual(len(calls),3)
                report=engine.read(root/'output/report.json');application=report['application']
                self.assertEqual(report['state'],'blocked');self.assertEqual(report['failedStep'],'apply')
                self.assertFalse(report['updated']);self.assertFalse(report['applied'])
                self.assertTrue(application['backup_complete']);self.assertEqual(application['restored'],not restore_failure)
                self.assertEqual(application['attempted'],attempted)
                manifest=engine.read(root/'output/apply-backup/manifest.json')
                for name in application['files']:
                    self.assertEqual((root/'output/apply-backup'/name).read_bytes(),original[name])
                    self.assertEqual(manifest['files'][name]['before_sha256'],sha(original[name]))
                if restore_failure:
                    self.assertEqual([row['file'] for row in application['restore_errors']],[attempted[0]])
                    self.assertNotEqual((root/attempted[0]).read_bytes(),original[attempted[0]])
                else:
                    self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)
                    previous=(root/'output/report.json').read_bytes()
                    with self.assertRaisesRegex(ValueError,'候选目录已存在'):
                        engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                    self.assertEqual((root/'output/report.json').read_bytes(),previous)

    def test_apply_receipt_is_written_after_all_files_and_failure_rolls_back(self):
        for receipt_failure in (False,True):
            with self.subTest(receipt_failure=receipt_failure),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root)
                original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
                self.update_patches(stack,root,effects,after,plan);calls=[]
                def run(command,**kwargs):
                    calls.append(command)
                    if len(calls)==1:
                        for name in engine.OUTPUTS:(root/'output/candidate'/name).write_text('candidate')
                stack.enter_context(patch.object(engine.subprocess,'run',side_effect=run))
                real_write=engine.write;receipts=[]
                def write(path,value):
                    if Path(path)==root/'output/report.json':
                        receipts.append(copy.deepcopy(value))
                        if value['applied']:
                            for name in value['files']:
                                self.assertEqual((root/name).read_bytes(),(root/'output/candidate'/name).read_bytes())
                            if receipt_failure:
                                Path(path).write_text('{')
                                raise OSError('synthetic receipt failure')
                    return real_write(path,value)
                stack.enter_context(patch.object(engine,'write',side_effect=write))
                if receipt_failure:
                    with self.assertRaisesRegex(OSError,'synthetic receipt failure'):
                        engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                    self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)
                    report=engine.read(root/'output/report.json')
                    self.assertFalse(report['applied']);self.assertTrue(report['application']['restored'])
                    self.assertEqual(report['state'],'blocked')
                else:
                    report=engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                    self.assertTrue(report['applied']);self.assertEqual(report['application']['state'],'applied')
                    self.assertEqual(len(receipts),1)

    def test_plan_must_match_frozen_baseline_before_build_or_no_change_return(self):
        for engine_changed,content_changed in ((True,True),(False,False)):
            with self.subTest(engine_changed=engine_changed),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root,engine_changed=engine_changed,content_changed=content_changed)
                original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
                baseline=engine.read(root/'baseline.json');baseline['engine_commit']='3'*40
                baseline['fingerprint']=baseline_fingerprint(baseline);engine.write(root/'baseline.json',baseline)
                self.update_patches(stack,root,effects,after,plan)
                inspect=stack.enter_context(patch.object(engine,'inspect'))
                run=stack.enter_context(patch.object(engine.subprocess,'run'))
                with self.assertRaisesRegex(ValueError,'未绑定冻结的已部署基线'):
                    engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
                inspect.assert_not_called();run.assert_not_called()
                self.assertFalse((root/'output/candidate').exists())
                self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)
                report=engine.read(root/'output/report.json')
                self.assertEqual(report['state'],'blocked');self.assertEqual(report['failedStep'],'baseline')
                self.assertEqual(report['issues'][0]['kind'],'plan_baseline_mismatch')
                self.assertEqual(report['issues'][0]['frozenEngineCommit'],'3'*40)

    def test_frozen_baseline_requires_matching_previous_lock_and_allows_bootstrap(self):
        for state,previous in (('ready','mismatch'),('ready','verified'),('bootstrap',None),('bootstrap','verified')):
            with self.subTest(state=state,previous=previous),TemporaryDirectory() as temporary,ExitStack() as stack:
                root=Path(temporary);effects,after,plan=self.update_fixture(root)
                baseline=engine.read(root/'baseline.json')
                if state=='bootstrap':
                    baseline.update(state='bootstrap',engine_commit=None,readyStageIds=[],**{key:None for key in HASH_FIELDS})
                else:
                    baseline['engine_commit']='3'*40
                    plan['base_commit']='3'*40
                if previous is not None:
                    plan['previous_lock']={**self.lock,'commit':('4' if previous=='mismatch' else '3')*40}
                baseline['fingerprint']=baseline_fingerprint(baseline);engine.write(root/'baseline.json',baseline)
                self.update_patches(stack,root,effects,after,plan)
                run=stack.enter_context(patch.object(engine.subprocess,'run'))
                if previous=='mismatch' or state=='bootstrap' and previous is not None:
                    with self.assertRaisesRegex(ValueError,'未绑定冻结的已部署基线'):
                        engine.update(root/'site',root/'output',root/'esbuild',plan,baseline_snapshot=root/'baseline.json')
                    run.assert_not_called()
                else:
                    report=engine.update(root/'site',root/'output',root/'esbuild',plan,baseline_snapshot=root/'baseline.json')
                    self.assertTrue(report['updated']);self.assertFalse(report['applied']);self.assertEqual(run.call_count,3)

    def test_update_requires_explicit_frozen_deployed_baseline(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary);effects,after,plan=self.update_fixture(root)
            with self.assertRaisesRegex(ValueError,'需要冻结的已部署模拟基线'):
                engine.update(root/'site',root/'output',root/'esbuild',plan)
            self.assertFalse((root/'output').exists())

    def test_changed_frozen_baseline_prevents_apply(self):
        with TemporaryDirectory() as temporary,ExitStack() as stack:
            root=Path(temporary);effects,after,plan=self.update_fixture(root)
            original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
            self.update_patches(stack,root,effects,after,plan);calls=[]
            def run(command,**kwargs):
                calls.append(command)
                if len(calls)==1:(root/'output/candidate/domain/upstream-contest-engine.mjs').write_text('built engine')
                if len(calls)==3:(root/'baseline.json').write_text('{}')
            stack.enter_context(patch.object(engine.subprocess,'run',side_effect=run))
            with self.assertRaisesRegex(ValueError,'基线在验证期间发生变化'):
                engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
            self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)

    def test_no_change_skips_build_and_apply(self):
        with TemporaryDirectory() as temporary,ExitStack() as stack:
            root=Path(temporary);effects,after,plan=self.update_fixture(root,engine_changed=False,content_changed=False)
            original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
            self.update_patches(stack,root,effects,after,plan)
            run=stack.enter_context(patch.object(engine.subprocess,'run'))
            report=engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
            self.assertFalse(report['updated']);run.assert_not_called()
            self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)

    def test_changed_detection_plan_is_rejected_before_build_or_apply(self):
        with TemporaryDirectory() as temporary,ExitStack() as stack:
            root=Path(temporary);effects,after,plan=self.update_fixture(root)
            original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
            self.update_patches(stack,root,effects,after,plan)
            changed=copy.deepcopy(plan);changed['lock']['files'][self.code]='0'*64
            run=stack.enter_context(patch.object(engine.subprocess,'run'))
            with self.assertRaisesRegex(ValueError,'自动引擎更新输入已变化'):engine.update(root/'site',root/'output',root/'esbuild',changed,apply=True,baseline_snapshot=root/'baseline.json')
            run.assert_not_called()
            self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)

    def test_candidate_snapshot_hash_change_is_rejected_before_build(self):
        with TemporaryDirectory() as temporary,ExitStack() as stack:
            root=Path(temporary);effects,after,plan=self.update_fixture(root)
            original={name:(root/name).read_bytes() for name in engine.OUTPUTS}
            self.update_patches(stack,root,effects,{**after,self.code:b'drift'},plan)
            run=stack.enter_context(patch.object(engine.subprocess,'run'))
            with self.assertRaisesRegex(ValueError,'候选引擎文件身份变化'):engine.update(root/'site',root/'output',root/'esbuild',plan,apply=True,baseline_snapshot=root/'baseline.json')
            run.assert_not_called()
            self.assertEqual({name:(root/name).read_bytes() for name in engine.OUTPUTS},original)

    def test_evidence_can_only_advance_when_all_recorded_fields_still_match(self):
        evidence={'statusEnchants':[{'id':'s','value':1}],'triggers':[{'id':'t','phase':2}],'searches':[{'id':'q','position':3}],'effectDefinitions':{'e':{'id':'e','value':4}}}
        tables={'ProduceExamStatusEnchant':[{'id':'s','value':1,'produceDescriptions':[]}],'ProduceExamTrigger':[{'id':'t','phase':2}],'ProduceCardSearch':[{'id':'q','position':3}]}
        master={'tables':{'ProduceExamEffect':[{'id':'e','definition':{'id':'e','value':4}}]}}
        verify_evidence(evidence,master,tables)
        for table in tables:
            changed=copy.deepcopy(tables);changed[table][0]['unexpected']=1
            with self.assertRaises(ValueError):verify_evidence(evidence,master,changed)
        changed=copy.deepcopy(master);changed['tables']['ProduceExamEffect'][0]['definition']['value']=5
        with self.assertRaises(ValueError):verify_evidence(evidence,changed,tables)

    def test_evidence_accepts_only_reviewed_defaults_added_to_existing_records(self):
        evidence={'statusEnchants':[],'triggers':[{'id':'t'}],'searches':[{'id':'q'}],
                  'effectDefinitions':{'e':{'id':'e','value':4}}}
        tables={'ProduceExamStatusEnchant':[],
                'ProduceExamTrigger':[{'id':'t','examMissionProduceDescriptions':[]}],
                'ProduceCardSearch':[{'id':'q','fusionCountMin':0,'fusionCountMax':0,
                                      'plan4GroupTypes':[],'isFusionTopOnly':False,
                                      'produceCardPickFusionType':'ProduceCardPickFusionType_Unknown'}]}
        definition={'id':'e','value':4,'produceExamPickFusionExchangeType':'ProduceExamPickFusionExchangeType_Unknown'}
        master={'tables':{'ProduceExamEffect':[{'id':'e','definition':definition}]}}
        self.assertEqual(verify_evidence(evidence,master,tables),{'e':definition})
        for table,field,value in [('ProduceExamTrigger','examMissionProduceDescriptions',[{'text':'新条件'}]),
                                  ('ProduceCardSearch','fusionCountMax',1),
                                  ('ProduceCardSearch','fusionCountMin',False),
                                  ('ProduceCardSearch','isFusionTopOnly',True)]:
            with self.subTest(field=field):
                changed=copy.deepcopy(tables)
                changed[table][0][field]=value
                with self.assertRaises(ValueError):
                    verify_evidence(evidence,master,changed)
        changed=copy.deepcopy(master)
        changed['tables']['ProduceExamEffect'][0]['definition']['produceExamPickFusionExchangeType']='non-default'
        with self.assertRaises(ValueError):
            verify_evidence(evidence,changed,tables)


CURRENT_CONTENT_INPUTS=('GAKUMAS_CONTEST_UPDATE_CONTENT','GAKUMAS_CONTEST_UPDATE_PLAN','GAKUMAS_CONTEST_UPDATE_BASELINE','GAKUMAS_CONTEST_UPDATE_ESBUILD')


@unittest.skipUnless(all(os.environ.get(name) for name in CURRENT_CONTENT_INPUTS),'需要显式固定内容、计划、已部署基线和 esbuild 才运行真实更新回归')
class CurrentContentUpdateTest(unittest.TestCase):
    def test_same_identity_source_name_and_cost_correction_runs_real_candidate_pipeline(self):
        from content_contract import validate_manifest,validate_part
        from build_contest_engine import canonical,digest,reviewed_identity
        content=Path(os.environ[CURRENT_CONTENT_INPUTS[0]]).resolve()
        manifest=validate_manifest((content/'manifest.json').read_bytes())
        for name in manifest['files']:validate_part(name,(content/name).read_bytes(),manifest)
        original=json.loads((content/'effects.json').read_text());master=copy.deepcopy(original)
        old=next(row for row in original['tables']['ProduceCard'] if row['id']=='p_card-02-ido-3_086' and row['upgradeCount']==0)
        key=canonical([old['id'],old['upgradeCount']])
        mapping='tools/contest-engine-reviewed-mappings.json'
        reviewed=engine.read(engine.ROOT/mapping)['cards'][key]
        # 本期原始记录可能已修订；核对固定身份，不能把本期摘要当作人工登记时的摘要。
        identity=reviewed['identity']
        self.assertEqual(reviewed_identity('cards',old,identity['engine']),identity)
        row=next(row for row in master['tables']['ProduceCard'] if row['id']==old['id'] and row['upgradeCount']==old['upgradeCount'])
        row['name']+=' (current-content regression)';row['definition']['name']=row['name'];row['definition']['stamina']+=1
        self.assertNotEqual(digest(row),digest(old))
        restored=copy.deepcopy(row);restored['name']=old['name'];restored['definition']['name']=old['definition']['name'];restored['definition']['stamina']-=1
        self.assertEqual(digest(restored),digest(old))
        master['revision']=digest({key:value for key,value in master.items() if key not in ('scope','revision')})
        fixed={name:sha((engine.ROOT/name).read_bytes()) for name in engine.OUTPUTS}
        with TemporaryDirectory() as temporary:
            workspace=Path(os.environ.get('GAKUMAS_CONTEST_UPDATE_OUTPUT',temporary)).resolve()
            if workspace!=Path(temporary):workspace.mkdir(parents=True,exist_ok=False)
            release=workspace/'site/content/releases/same-identity-regression';release.mkdir(parents=True)
            for name in manifest['files']:(release/name).write_bytes((content/name).read_bytes())
            raw=(canonical(master)+'\n').encode();(release/'effects.json').write_bytes(raw)
            manifest=copy.deepcopy(manifest);manifest['version']='same-identity-regression'
            manifest['files']['effects.json'].update(bytes=len(raw),sha256=sha(raw),revision=master['revision'])
            manifest['master_revision']=digest({name:row.get('revision') for name,row in manifest['files'].items()})
            manifest_raw=(canonical(manifest)+'\n').encode();(release/'manifest.json').write_bytes(manifest_raw)
            engine.write(workspace/'site/content/channel.json',{'version':manifest['version'],'manifest':'releases/'+manifest['version']+'/manifest.json','sha256':sha(manifest_raw)})
            (workspace/'site/content-config.mjs').write_text('export const contentConfig={channelURL:"./content/channel.json"};\n')
            report=engine.update(workspace/'site',workspace/'update',Path(os.environ[CURRENT_CONTENT_INPUTS[3]]),
                                 engine.read(os.environ[CURRENT_CONTENT_INPUTS[1]]),baseline_snapshot=Path(os.environ[CURRENT_CONTENT_INPUTS[2]]))
            self.assertTrue(report['updated']);self.assertFalse(report['applied'])
            built=engine.read(workspace/'update/build.json');audit=engine.read(workspace/'update/audit.json')
            resolution=next(value for value in built['reviewedMappingResolutions'] if value['mappingKind']=='cards' and value['key']==key)
            self.assertEqual(resolution['resolution'],'reviewed_identity_preserved')
            self.assertEqual(resolution['reviewedSourceSha256'],reviewed['sourceSha256'])
            self.assertEqual(resolution['reviewedEngineSha256'],reviewed['engineSha256'])
            self.assertEqual(resolution['reviewedIdentity'],identity)
            self.assertEqual(resolution['candidateIdentity'],identity)
            self.assertEqual(resolution['identityEvidence'],reviewed['identityEvidence'])
            self.assertEqual(resolution['sourceSha256'],digest(row))
            candidate=engine.read(workspace/'update/candidate'/mapping)['cards'][key]
            self.assertEqual(candidate,{**reviewed,'sourceSha256':digest(row),'engineSha256':resolution['engineSha256']})
            self.assertTrue(audit['candidatePoolChecked']);self.assertEqual(audit['summary']['unsupported'],0)
            self.assertEqual(audit['summary']['stageFailures'],0);self.assertEqual(audit['newUnsupported'],[])
            self.assertEqual(next(value['fingerprint'] for value in audit['auditedRecords'] if value['table']=='ProduceCard' and value['id']==row['id'] and value['upgradeCount']==0),digest(row))
            self.assertEqual({name:sha((engine.ROOT/name).read_bytes()) for name in engine.OUTPUTS},fixed)
            engine.write(workspace/'same-identity-regression.json',{'synthetic':True,'sourceKey':key,'oldRecordSha256':digest(old),'currentRecordSha256':digest(row),'changedFields':['name','definition.name','definition.stamina'],'updated':report['updated'],'applied':report['applied'],'candidatePoolChecked':audit['candidatePoolChecked'],'summary':audit['summary']})


if __name__=='__main__':unittest.main()
