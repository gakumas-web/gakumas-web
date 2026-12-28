"""核验单卡隔离从原始记录、运行时拒绝到发布回执的边界。"""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import audit_contest_candidate as audit
import build_contest_engine as builder
import update_contest_engine as update
from contest_engine_tables import STAMINA_QUARANTINE as FIXED
from test_contest_candidate_audit import content, audit_result


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        fixture = update.read(ROOT / 'tests/fixtures/public-data/contest-stamina-quarantine.json')
        self.row, self.target = fixture['record'], fixture['engine']
        self.key = builder.canonical([self.row['id'], self.row['upgradeCount']])

    def test_only_the_pinned_conflict_is_quarantined_and_correction_rematches(self):
        def match(target):
            lookup = {(builder.normalized(target['name']), target['upgraded'], target['plan']): target}
            return builder.match_skill_card(self.row, [target], lookup, {}, {}, {}, [])

        target, reason = match(self.target)
        self.assertIsNone(target)
        self.assertEqual(reason, 'effect_mismatch')
        self.assertEqual(builder.quarantine_card(self.row, [self.target], reason), FIXED)
        corrected = {**self.target, 'cost': 'cost-=2'}
        self.assertEqual(match(corrected), (corrected, 'name'))
        for row, targets, method in [
            ({**self.row, 'text': 'changed'}, [self.target], reason),
            ({**self.row, 'upgradeCount': 1}, [self.target], reason),
            (self.row, [corrected], reason),
            (self.row, [{**self.target, 'actions': 'changed'}], reason),
            (self.row, [{**self.target, 'cost': 'cost-=5'}], reason),
            (self.row, [self.target, {**self.target, 'id': 999}], reason),
            (self.row, [self.target, {**self.target, 'id': 999, 'name': '頭上 に注意！'}], reason),
            (self.row, [self.target], 'structure_mismatch'),
        ]:
            with self.subTest(method=method):
                self.assertIsNone(builder.quarantine_card(row, targets, method))

    def test_summary_cannot_hide_more_failures_or_reuse_supported_records(self):
        ids = ['contest:pvp_rate_config-57:0']
        result = audit_result(ids)
        result.update(quarantinedCards=[FIXED], auditedRecords=[])
        result['summary'].update(supported=2, quarantined=1)
        self.assertEqual(audit.check_audit_result(result, ids, [], 0), 'passed')
        for changes in [
            {'summary': {**result['summary'], 'supported': 3}},
            {'summary': {**result['summary'], 'quarantined': True}},
            {'quarantinedCards': [FIXED, FIXED]},
            {'quarantinedCards': [{**FIXED, 'upgradeCount': False}]},
            {'quarantinedCards': [{**FIXED, 'engineFingerprint': '0' * 64}]},
            {'auditedRecords': [{'table': 'ProduceCard', **FIXED}]},
            {'unsupported': [FIXED]},
        ]:
            with self.subTest(changes=changes), self.assertRaises(audit.AuditError):
                audit.check_audit_result({**result, **changes}, ids, [], 0)

    def test_unknown_changes_cannot_restore_name_or_reviewed_mapping(self):
        corrected = {**self.target, 'cost': 'cost-=2'}
        def match(row, targets):
            target = targets[0]
            lookup = {(builder.normalized(target['name']), target['upgraded'], target['plan']): target}
            return builder.match_skill_card(row, targets, lookup, {}, {}, {}, [])

        old = {**self.row, 'definition': {**self.row['definition'], 'stamina': 4}}
        self.assertEqual(match(old, [self.target]), (self.target, 'name'))
        self.assertEqual(match(self.row, [corrected]), (corrected, 'name'))
        for changes in [{'cost': ''}, {'cost': 'cost-=turnsElapsed'}, {'cost': 'cost-=2;cost-=1'},
                        {'cost': 'cost-=3'}, {'actions': 'motivation+=1'}, {'conditions': ''},
                        {'limit': 2}, {'id': 999}, {'name': '別名'}, {'availableCustomizations': '42'}]:
            target = {**corrected, **changes}
            with self.subTest(changes=changes):
                found, reason = match(self.row, [target])
                self.assertIsNone(found)
                self.assertIsNone(builder.quarantine_card(self.row, [target], reason))
                reviewed = {'cards': {self.key: {'engineId': target['id'], 'sourceSha256': FIXED['fingerprint'],
                    'engineSha256': builder.digest(target), 'identity': builder.reviewed_identity('cards', self.row, target)}}}
                with self.assertRaises(builder.ReviewedMappingError):
                    builder.reviewed_target(reviewed, 'cards', self.key, self.row, [target], match_method=reason)
        self.assertIsNone(match({**self.row, 'text': 'changed'}, [corrected])[0])
        for duplicate in [{**corrected, 'id': 999, 'name': '頭上 に注意！'}, {**corrected, 'name': '別名'}]:
            self.assertIsNone(match(self.row, [corrected, duplicate])[0])

    def test_real_runtime_and_audit_exclude_only_the_confirmed_card(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = audit.copy_program(ROOT, root, audit._program_inputs(ROOT))
            # 仅在隔离的测试程序中替换映射，实际执行固定引擎和正式审计器。
            path = program / 'domain/contest-engine-map.mjs'
            mapping = json.loads(path.read_text().split('export const contestEngineMap=')[1].strip().rstrip(';'))
            mapping['cards'].pop(self.key)
            mapping['quarantinedCards'] = {self.key: FIXED}
            path.write_text('export const contestEngineMap=' + builder.canonical(mapping) + ';\n')
            probe = """
                import {validateContestOptimizationOptions} from './domain/contest-engine-runner.mjs';
                import {readFileSync} from 'node:fs';
                const record=JSON.parse(readFileSync(0,'utf8'));
                const reference={id:record.id,upgradeCount:0,customizes:[]};
                const entry={record,reference,customizations:[]};
                const options=[entry,{...entry,record:{...record,text:'changed'}},
                    {...entry,reference:{...reference,customizes:[{id:'extra',customizeCount:1}]}},
                    {...entry,customizations:[{}]}].map((entry,key)=>({kind:'card',entry,key}));
                const result=await validateContestOptimizationOptions(options);
                console.log(JSON.stringify(result.unsupported.map(row=>row.details[0].reason)));
            """
            reasons = subprocess.check_output(['node', '--input-type=module', '-e', probe], cwd=program,
                                              input=builder.canonical(self.row), text=True)
            self.assertEqual(json.loads(reasons), ['stamina_mismatch'] + ['definition_mismatch'] * 3)
            recovery = """
                import {validateContestOptimizationOptions} from './domain/contest-engine-runner.mjs';
                import {contestEngineMap as map} from './domain/contest-engine-map.mjs';
                import {SkillCards} from './domain/upstream-contest-engine.mjs';
                import {readFileSync} from 'node:fs';
                const record=JSON.parse(readFileSync(0,'utf8')),key=JSON.stringify([record.id,0]);
                const {engineId,fingerprint}=map.quarantinedCards[key];
                delete map.quarantinedCards[key];map.cards[key]=[engineId,fingerprint];
                const target=SkillCards.getById(engineId),cost=structuredClone(target.cost);
                const entry={record,reference:{id:record.id,upgradeCount:0,customizes:[]},customizations:[]};
                const supported=async()=> (await validateContestOptimizationOptions([{key,kind:'card',entry}])).supported.length;
                const results=[await supported()];
                target.cost=[];results.push(await supported());
                target.cost=cost;cost[0].actions[0].rhs={type:'identifier',name:'turnsElapsed'};results.push(await supported());
                cost[0].actions[0].rhs={type:'number',value:2};results.push(await supported());
                target.actions=[];results.push(await supported());
                console.log(JSON.stringify(results));
            """
            supported = subprocess.check_output(['node', '--input-type=module', '-e', recovery], cwd=program,
                                                input=builder.canonical(self.row), text=True)
            self.assertEqual(json.loads(supported), [0, 0, 0, 1, 0])
            fixture = update.read(ROOT / 'tests/fixtures/public-data/contest-engine.json')
            request = fixture['requests'][0]
            parts = root / 'parts'
            content(parts)
            data = {name: update.read(parts / (name + '.json')) for name in audit.SCOPES}
            good = request['cards'][0]['record']
            data['effects']['tables']['ProduceCard'] = [good, self.row]
            data['progression']['contests'] = {'tables': {'PvpRateConfig': [], 'ExamSetting': []}, 'stagePresets': []}
            files = {name + '.json': audit.canonical(value) for name, value in data.items()}
            site = audit._site({'files': files, 'manifest': {'files': {
                name: {'sha256': audit.sha(raw)} for name, raw in files.items()}}}, root)
            report = root / 'audit.json'
            command = ['node', str(program / 'tools/audit_contest_engine.mjs'), '--site', str(site),
                       '--program', str(program), '--baseline', str(ROOT / 'tools/contest-engine-compatibility-baseline.json'),
                       '--report', str(report)]
            actual = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            result = update.read(report)
            self.assertEqual(result['quarantinedCards'], [FIXED])
            self.assertEqual(result['summary']['quarantined'], 1)
            self.assertEqual(result['summary']['total'], result['summary']['supported'] + 1)
            self.assertEqual(result['unsupported'], [])
            self.assertEqual(result['newUnsupported'], [])
            self.assertEqual([r['id'] for r in result['auditedRecords']], [good['id']])
            self.assertEqual(audit.check_audit_result(result, [], [], 0), 'passed')
            update.write(root / 'build.json', {'quarantinedCards': [FIXED]})
            self.assertEqual(update.verified_quarantine(root), [FIXED])
            update.write(root / 'build.json', {'quarantinedCards': []})
            with self.assertRaises(ValueError):
                update.verified_quarantine(root)
            strict = subprocess.run(command + ['--strict'], capture_output=True)
            self.assertEqual(strict.returncode, 1)
            self.assertEqual(update.read(report)['state'], 'blocked')
            normal = builder.canonical([good['id'], good['upgradeCount']])
            mapped = mapping['cards'].pop(normal)
            path.write_text('export const contestEngineMap=' + builder.canonical(mapping) + ';\n')
            extra = subprocess.run(command, capture_output=True)
            self.assertEqual(extra.returncode, 1)
            failed = update.read(report)
            self.assertEqual(failed['quarantinedCards'], [FIXED])
            self.assertEqual(failed['summary']['newUnsupported'], 1)
            self.assertEqual(failed['newUnsupported'][0]['id'], good['id'])
            with self.assertRaisesRegex(audit.AuditError, 'new_unsupported_candidates'):
                audit.check_audit_result(failed, [], [], 1)
            mapping['cards'][normal] = mapped
            mapping['quarantinedCards'][self.key] = {**FIXED, 'sourceCost': 3}
            path.write_text('export const contestEngineMap=' + builder.canonical(mapping) + ';\n')
            forged = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(forged.returncode, 0)
            self.assertIn('隔离技能卡', forged.stderr)


if __name__ == '__main__':
    unittest.main()
