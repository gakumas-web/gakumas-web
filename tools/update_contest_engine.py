"""将固定来源的上游引擎更新放入隔离候选；生成、回归和审计全部通过后才应用。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from contest_engine_tables import parse_csv,valid_quarantine_report
from contest_baseline_contract import read_baseline_snapshot
from public_git import fetched, git
from site_metadata import read_metadata

ROOT=Path(__file__).resolve().parents[1]
REPOSITORY='https://github.com/gakumas-tools/gakumas-tools.git'
LOCK=ROOT/'tools/contest-engine-source.json'
RECORD_TABLES={f'packages/gakumas-data/json/{name}.json' for name in ['skill_cards','p_items','p_idols','stages']}
OUTPUTS=['tools/contest-engine-source.json','tools/contest-engine-reviewed-mappings.json','tools/contest-status-effects.json','domain/upstream-contest-engine.mjs','domain/contest-engine-map.mjs','domain/contest-stage-index.mjs','THIRD_PARTY.md']


def sha(raw):return hashlib.sha256(raw).hexdigest()
def read(path):return json.loads(Path(path).read_text())
def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def latest_commit():
    (ROOT/'local').mkdir(exist_ok=True)
    fields=git(ROOT/'local','ls-remote',REPOSITORY,'HEAD').decode().split()
    if len(fields)!=2 or fields[1]!='HEAD' or not re.fullmatch('[a-f0-9]{40}',fields[0]):
        raise ValueError('引擎提交身份无效')
    return fields[0]


def runtime_objects(root,commit):
    tree=git(root,'ls-tree','-rt',commit,'LICENSE','packages/gakumas-data','packages/gakumas-engine').decode().splitlines()
    files={};trees=set();names={line.split('\t')[1] for line in tree}
    for line in tree:
        metadata,name=line.split('\t');mode,kind,oid=metadata.split()
        if kind=='tree':
            trees.add(oid)
            continue
        if name!='LICENSE' and Path(name).suffix not in ('.js','.mjs','.cjs','.json','.csv'):continue
        # 历史来源由 JSON 驱动，保留其既有锁；切换后的 CSV 才属于运行输入。
        if Path(name).suffix=='.csv' and name.replace('/csv/','/json/').removesuffix('.csv')+'.json' in names:continue
        if mode!='100644' or kind!='blob':raise ValueError('引擎运行文件类型变化：'+name)
        files[name]=oid
    return files,trees


def read_snapshot(repo,commit):
    files,_=runtime_objects(repo,commit)
    return {name:git(repo,'cat-file','blob',oid) for name,oid in files.items()}


def cached_snapshot(root,commit):
    # 缓存只含 Git 对象，不恢复仓库配置、引用、索引或钩子。空仓库内重新验包并从指定提交遍历。
    if not re.fullmatch('[a-f0-9]{40}',commit):raise ValueError('引擎提交身份无效')
    pack=Path(root)/'packs'/(commit+'.pack')
    if pack.is_symlink() or not pack.is_file() or pack.stat().st_size>64*1024*1024:
        raise ValueError('引擎对象包不存在或无效')
    with TemporaryDirectory(dir=root) as repo:
        git(repo,'init','--quiet')
        git(repo,'index-pack','--stdin',input=pack.read_bytes())
        if git(repo,'cat-file','-t',commit).strip()!=b'commit':
            raise ValueError('引擎缓存提交身份无效')
        return read_snapshot(repo,commit)


def snapshot(root,commit,*,deadline=None):
    if not re.fullmatch('[a-f0-9]{40}',commit):raise ValueError('引擎提交身份无效')
    root=Path(root)
    packs=root/'packs'
    packs.mkdir(parents=True,exist_ok=True)
    pack=packs/(commit+'.pack')
    if pack.exists():
        try:
            files=cached_snapshot(root,commit)
        except (RuntimeError,ValueError):
            print(f'引擎对象包无效，重新读取固定提交 {commit[:12]}。',file=sys.stderr)
        else:
            print(f'已校验引擎对象包 {commit[:12]}。')
            return files

    def blobs(repo,revision):
        return sorted(set(runtime_objects(repo,revision)[0].values()))

    with fetched(root,REPOSITORY,commit,blobs=blobs,deadline=deadline) as repo:
        files,trees=runtime_objects(repo,commit)
        # 仅封装本次提交、路径证明和实际运行文件，不包含历史及无关图片。
        objects={commit,git(repo,'rev-parse',commit+'^{tree}').decode().strip(),*trees,*files.values()}
        raw=git(repo,'pack-objects','--stdout',input=('\n'.join(sorted(objects))+'\n').encode())
        with TemporaryDirectory(dir=root) as temporary:
            pending=Path(temporary)/'packs'/pack.name
            pending.parent.mkdir()
            pending.write_bytes(raw)
            result=cached_snapshot(temporary,commit)
            pending.replace(pack)
    return result


def assess(lock,before,after,commit):
    if set(before)!=set(lock['files']) or any(sha(raw)!=lock['files'][name] for name,raw in before.items()):raise ValueError('已固定引擎与来源锁不一致')
    # 署名与打包声明固定采用当前许可证，许可证变化必须另行维护。
    if before.get('LICENSE')!=after.get('LICENSE'):raise ValueError('引擎许可证发生变化')
    # 消费端按 ID 建索引，重复或非整数 ID 会使名称匹配与实际执行对象不一致。
    record_tables=RECORD_TABLES|{name.replace('/json/','/csv/').removesuffix('.json')+'.csv' for name in RECORD_TABLES}
    for name in sorted(record_tables&set(after)):
        rows=parse_csv(after[name]) if name.endswith('.csv') else json.loads(after[name])
        if not isinstance(rows,list):raise ValueError('引擎记录表必须是数组：'+name)
        seen=set()
        for row in rows:
            if not isinstance(row,dict) or type(row.get('id')) is not int or row['id'] in seen:raise ValueError('引擎记录 ID 无效或重复：'+name)
            seen.add(row['id'])
    changes={'added':sorted(set(after)-set(before)),
             'modified':sorted(name for name in set(before)&set(after) if before[name]!=after[name]),
             'removed':sorted(set(before)-set(after))}
    # 候选只表示来源已固定；记录、代码和文件集合变更均须经过后续完整验证。
    status='candidate' if any(changes.values()) else 'unchanged'
    selected=commit if status=='candidate' else lock['commit']
    return {'format':1,'base_commit':lock['commit'],'candidate_commit':commit,'selected_commit':selected,'status':status,'changes':changes,'reasons':[],
            'lock':{'repository':lock['repository'],'commit':selected,'files':{name:sha(raw) for name,raw in sorted((after if status=='candidate' else before).items())}}}


def inspect(commit=None,previous=None):
    lock=read(LOCK);commit=commit or latest_commit()
    if not re.fullmatch('[a-f0-9]{40}',commit):raise ValueError('引擎提交身份无效')
    (ROOT/'local').mkdir(exist_ok=True)
    cache=ROOT/'local/engine-source-cache';before=snapshot(cache,lock['commit']);repository_base=lock['commit'];accepted_previous=None
    assess(lock,before,before,lock['commit'])
    if previous is not None:
        prior=previous.get('commit','')
        if previous.get('repository')!=lock['repository'] or not re.fullmatch('[a-f0-9]{40}',prior):raise ValueError('线上引擎来源格式无效')
        prior_files=before if prior==lock['commit'] else snapshot(cache,prior)
        if {name:sha(raw) for name,raw in prior_files.items()}!=previous.get('files'):raise ValueError('线上引擎来源哈希不一致')
        # 已部署版本经真实来源与哈希验证后即可作为基线，不再限制其相对源码版为纯追加。
        if prior!=lock['commit']:lock=previous;before=prior_files;accepted_previous=previous
    after=before if commit==lock['commit'] else snapshot(cache,commit)
    return {**assess(lock,before,after,commit),'repository_base_commit':repository_base,'previous_lock':accepted_previous}


def download(url,limit=128*1024*1024):
    with urlopen(Request(url,headers={'User-Agent':'gakumas-engine-update','Cache-Control':'no-cache'}),timeout=90) as response:raw=response.read(limit+1)
    if len(raw)>limit:raise ValueError('引擎参考文件超过大小限制')
    return raw


def deployed_lock(site_url):
    try:return json.loads(read_metadata(site_url.rstrip('/')+'/content/engine-source.json'))
    except HTTPError as error:
        if error.code!=404:raise
        return None


def verify_evidence(evidence,master,tables):
    extra={'produceDescriptions','playProduceDescriptions','playEffectProduceDescriptions'}
    # 兼容原记录新增的已核实默认值，保留对非默认融合条件和触发变化的阻断。
    defaults_by_table={
        'ProduceExamTrigger':{'examMissionProduceDescriptions':[]},
        'ProduceCardSearch':{'fusionCountMin':0,'fusionCountMax':0,'plan4GroupTypes':[],
                             'isFusionTopOnly':False,'produceCardPickFusionType':'ProduceCardPickFusionType_Unknown'},
    }
    for key,name in [('statusEnchants','ProduceExamStatusEnchant'),('triggers','ProduceExamTrigger'),('searches','ProduceCardSearch')]:
        rows={row['id']:row for row in tables[name]}
        defaults=defaults_by_table.get(name,{})
        for old in evidence[key]:
            current=rows.get(old['id'])
            if current is None or any(current.get(key)!=value for key,value in old.items()):
                raise ValueError('持续效果补充证据发生变化：'+old['id'])
            for field in set(current)-set(old)-extra:
                if field not in defaults or type(current[field]) is not type(defaults[field]) or current[field]!=defaults[field]:
                    raise ValueError('持续效果补充证据发生变化：'+old['id'])
    effects={row['id']:row['definition'] for row in master['tables']['ProduceExamEffect']}
    fusion_field='produceExamPickFusionExchangeType'
    verified={}
    for key,expected in evidence['effectDefinitions'].items():
        current=effects.get(key)
        if current!=expected and (fusion_field in expected or current!={
                **expected,fusion_field:'ProduceExamPickFusionExchangeType_Unknown'}):
            raise ValueError('已核对效果定义发生变化：'+key)
        verified[key]=current
    return verified


def prepare_evidence(evidence,master,upstream_commit):
    if evidence['contentRevision']==master['revision']:return evidence
    if not re.fullmatch('[a-f0-9]{40}',upstream_commit):raise ValueError('内容原始表提交无效')
    import yaml
    tables={};hashes={}
    for name in ['ProduceExamStatusEnchant','ProduceExamTrigger','ProduceCardSearch']:
        raw=download('https://raw.githubusercontent.com/vertesan/gakumasu-diff/'+upstream_commit+'/'+name+'.yaml')
        hashes[name+'.yaml']=sha(raw);tables[name]=yaml.load(raw,Loader=yaml.CSafeLoader)
    definitions=verify_evidence(evidence,master,tables)
    return {**evidence,'effectDefinitions':definitions,'contentRevision':master['revision'],
            'source':{**evidence['source'],'commit':upstream_commit,'files':hashes}}


def site_content(site):
    from content_contract import validate_manifest,validate_part
    site=Path(site).resolve();channel=read(site/'content/channel.json');release=(site/'content'/channel['manifest']).resolve()
    if not release.is_relative_to(site/'content'):raise ValueError('内容清单越出站点目录')
    raw=release.read_bytes()
    if sha(raw)!=channel['sha256']:raise ValueError('内容频道哈希不一致')
    manifest=validate_manifest(raw,channel['version'])
    for name in manifest['files']:validate_part(name,(release.parent/name).read_bytes(),manifest)
    return manifest,release.parent/'effects.json'


def run_validation(command,step,**kwargs):
    try:subprocess.run(command,check=True,**kwargs)
    except subprocess.CalledProcessError as error:
        error.engine_update_step=step
        raise


def verified_quarantine(output):
    try:
        built=read(output/'build.json');audit=read(output/'audit.json')
        if not valid_quarantine_report(audit) or not isinstance(built,dict):
            raise ValueError('模拟审计隔离记录无效')
        summary=audit['summary']
        if (audit.get('candidatePoolChecked') is not True or audit.get('state') not in ('passed','partial')
                or any(type(summary.get(k)) is not int or summary[k]<0 for k in ('total','supported','unsupported','newUnsupported','stageFailures'))
                or summary['newUnsupported'] or summary['stageFailures'] or audit.get('newUnsupported')!=[]
                or not isinstance(audit.get('unsupported'),list) or len(audit['unsupported'])!=summary['unsupported']
                or summary['total']!=summary['supported']+summary['unsupported']+summary['quarantined']
                or json.dumps(built.get('quarantinedCards'),sort_keys=True)!=json.dumps(audit['quarantinedCards'],sort_keys=True)):
            raise ValueError('模拟构建与审计报告不一致')
        return audit['quarantinedCards']
    except (ValueError,OSError) as error:
        error.engine_update_step='audit'
        raise


def verify_plan_baseline(plan,baseline):
    previous=plan.get('previous_lock')
    previous_commit=previous.get('commit') if isinstance(previous,dict) else plan.get('repository_base_commit')
    expected=baseline['engine_commit'] if baseline['state']=='ready' else plan.get('repository_base_commit')
    if (plan.get('base_commit')!=expected or previous_commit!=expected
            or baseline['state']=='bootstrap' and previous is not None):
        error=ValueError('自动引擎更新计划未绑定冻结的已部署基线，请基于该冻结版本重新生成固定计划')
        error.engine_update_step='baseline'
        error.engine_update_issue={'kind':'plan_baseline_mismatch','planBaseCommit':plan.get('base_commit'),
                                   'planPreviousCommit':previous_commit,'frozenEngineCommit':baseline['engine_commit']}
        raise error


def apply_outputs(candidate,output,changed,report):
    backup=output/'apply-backup'
    application={'backup':'apply-backup','files':{},'attempted':[],'backup_complete':False}
    try:
        # 在任何写回之前保留全部原文件及双侧哈希，失败时不删除恢复依据。
        backup.mkdir()
        for name in changed:
            saved=backup/name;saved.parent.mkdir(parents=True,exist_ok=True)
            before=sha((ROOT/name).read_bytes())
            shutil.copyfile(ROOT/name,saved)
            if sha(saved.read_bytes())!=before:raise OSError('引擎产物备份哈希不一致：'+name)
            application['files'][name]={'before_sha256':before,
                                        'after_sha256':sha((candidate/name).read_bytes())}
        write(backup/'manifest.json',{'files':application['files']})
        application['backup_complete']=True
        for name in changed:
            # 失败的复制也可能截断目标，因此必须先登记尝试，再复制和核对。
            application['attempted'].append(name)
            shutil.copyfile(candidate/name,ROOT/name)
            if sha((ROOT/name).read_bytes())!=application['files'][name]['after_sha256']:
                raise OSError('引擎产物写回后哈希不一致：'+name)
        result={**report,'applied':True,'application':{**application,'state':'applied'}}
        write(output/'report.json',result)
        return result
    except Exception as error:
        failures=[]
        for name in reversed(application['attempted']):
            try:
                shutil.copyfile(backup/name,ROOT/name)
                if sha((ROOT/name).read_bytes())!=application['files'][name]['before_sha256']:
                    raise OSError('恢复后哈希不一致')
            except OSError as restore_error:
                failures.append({'file':name,'kind':type(restore_error).__name__,'message':str(restore_error)})
        error.engine_update_step='apply'
        error.engine_update_application={**application,'state':'failed','restored':not failures,'restore_errors':failures}
        raise


def _update(site,output,esbuild,plan=None,apply=False,baseline_snapshot=None):
    if baseline_snapshot is None:raise ValueError('需要冻结的已部署模拟基线 --baseline-snapshot')
    baseline_snapshot=Path(baseline_snapshot).resolve();baseline_bytes=baseline_snapshot.read_bytes();baseline=read_baseline_snapshot(baseline_snapshot)
    manifest,effects=site_content(site);master=read(effects);output=Path(output);output.mkdir(parents=True,exist_ok=True)
    if any((output/name).exists() for name in ('candidate','plan.json','report.json','apply-backup')):
        raise ValueError('引擎候选目录已存在，请使用新的输出目录')
    # 检测阶段的固定提交在构建阶段再次核对，不在两次读取之间改用新的 HEAD。
    supplied_plan=plan is not None
    if plan is None:
        config=ROOT/'resources/content-publication.json'
        previous=deployed_lock(read(config)['site_url']) if config.exists() else None
        plan=inspect(previous=previous)
    write(output/'plan.json',plan)
    verify_plan_baseline(plan,baseline)
    if supplied_plan and inspect(plan['candidate_commit'],plan.get('previous_lock'))!=plan:
        raise ValueError('自动引擎更新输入已变化')
    mapping=(ROOT/'domain/contest-engine-map.mjs').read_text().split('export const contestEngineMap=',1)[1].strip().removesuffix(';')
    current=json.loads(mapping)['source']
    if current['commit']==plan['selected_commit'] and current['effectsSha256']==sha(effects.read_bytes()):
        report={'updated':False,'plan':plan,'baseline_snapshot_sha256':sha(baseline_bytes),'deployedBaseline':baseline};write(output/'report.json',report);return report
    candidate=output/'candidate'
    candidate.mkdir();(candidate/'local').mkdir();(candidate/'tools').mkdir()
    for directory in ['domain','application','locales','tests']:shutil.copytree(ROOT/directory,candidate/directory,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for name in ['resources.mjs','image-config.mjs','i18n.mjs','THIRD_PARTY.md']:shutil.copyfile(ROOT/name,candidate/name)
    for name in ['build_contest_engine.py','contest_engine_tables.py','contest_status_effects.py','contest-engine-source.json','contest-engine-reviewed-mappings.json','contest-status-effects.json']:shutil.copyfile(ROOT/'tools'/name,candidate/'tools'/name)
    source=output/'source';source.mkdir();files=snapshot(ROOT/'local/engine-source-cache',plan['selected_commit'])
    if {name:sha(raw) for name,raw in files.items()}!=plan['lock']['files']:raise ValueError('候选引擎文件身份变化')
    for name,raw in files.items():path=source/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
    write(candidate/'tools/contest-engine-source.json',plan['lock'])
    reviewed=read(candidate/'tools/contest-engine-reviewed-mappings.json');reviewed.update(engineCommit=plan['selected_commit'],effectsRevision=master['revision']);write(candidate/'tools/contest-engine-reviewed-mappings.json',reviewed)
    evidence=prepare_evidence(read(candidate/'tools/contest-status-effects.json'),master,manifest['upstream_commit']);write(candidate/'tools/contest-status-effects.json',evidence)
    attribution=(candidate/'THIRD_PARTY.md').read_text().replace(plan['repository_base_commit'],plan['selected_commit']);(candidate/'THIRD_PARTY.md').write_text(attribution)
    run_validation([sys.executable,'-B',str(candidate/'tools/build_contest_engine.py'),'--source',str(source.resolve()),'--effects',str(effects),'--esbuild',str(Path(esbuild).resolve()),'--report',str((output/'build.json').resolve())],'build')
    run_validation(['node','--test','tests/contest-engine.test.mjs','tests/contest-reviewed-mappings.test.mjs'],'regressions',cwd=candidate,env={**os.environ,'GAKUMAS_CONTEST_TEST_EFFECTS':str(effects.resolve())})
    run_validation(['node',str(ROOT/'tools/audit_contest_engine.mjs'),'--site',str(Path(site).resolve()),'--program',str(candidate.resolve()),'--baseline-snapshot',str(baseline_snapshot),'--baseline',str(ROOT/'tools/contest-engine-compatibility-baseline.json'),'--report',str((output/'audit.json').resolve())],'audit')
    if baseline_snapshot.read_bytes()!=baseline_bytes:raise ValueError('已部署模拟基线在验证期间发生变化')
    quarantine=verified_quarantine(output)
    changed=[name for name in OUTPUTS if (ROOT/name).read_bytes()!=(candidate/name).read_bytes()]
    report={'updated':bool(changed),'applied':False,'files':changed,'plan':plan,'baseline_snapshot_sha256':sha(baseline_bytes),'deployedBaseline':baseline}
    report['quarantinedCards']=quarantine
    if apply:return apply_outputs(candidate,output,changed,report)
    write(output/'report.json',report)
    return report


def update(site,output,esbuild,plan=None,apply=False,baseline_snapshot=None):
    try:return _update(site,output,esbuild,plan,apply,baseline_snapshot)
    except (ValueError,RuntimeError,KeyError,TypeError,OSError,subprocess.CalledProcessError) as error:
        output=Path(output)
        # 保留首轮失败及其固定输入，重复使用候选目录时不覆盖原诊断。
        application=getattr(error,'engine_update_application',None)
        if (output/'plan.json').exists() and (not (output/'report.json').exists() or application is not None):
            report={'updated':False,'applied':False,'state':'blocked','failedStep':getattr(error,'engine_update_step','prepare'),
                    'plan':read(output/'plan.json'),'issues':[getattr(error,'engine_update_issue',{'kind':type(error).__name__,'message':str(error)})]}
            if application is not None:report['application']=application
            if isinstance(error,subprocess.CalledProcessError):report['exitCode']=error.returncode
            write(output/'report.json',report)
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--site',type=Path);parser.add_argument('--output',type=Path,default=ROOT/'local/engine-update');parser.add_argument('--esbuild',type=Path);parser.add_argument('--plan',type=Path);parser.add_argument('--apply',action='store_true');parser.add_argument('--baseline-snapshot',type=Path,required=True);args=parser.parse_args()
    if not args.site or not args.esbuild:parser.error('更新必须提供 --site 和 --esbuild')
    report=update(args.site,args.output,args.esbuild,read(args.plan) if args.plan else None,args.apply,args.baseline_snapshot)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as stream:stream.write('updated='+str(report['updated']).lower()+'\n')
    print(json.dumps({'updated':report['updated'],'status':report['plan']['status'],'commit':report['plan']['selected_commit']},ensure_ascii=False))


if __name__=='__main__':main()
