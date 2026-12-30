"""仅定时同步的首次瞬态取源失败可以暂缓；未知状态必须失败。"""
from datetime import datetime, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import sys

from contest_engine_block_receipt import scheduled_first_attempt
from public_git import TransientExhausted
import sync_content


REPOSITORY = 'gakumas-web/gakumas-web'
WORKFLOW = '.github/workflows/content.yml'
RESET = '确认本轮取源成功（v1）'
DEFER = '确认 deferred 并跳过发布（v1）'
EVIDENCE = Path('local/sync-network.json')
MAX_AGE = timedelta(hours=48)


def require(ok, message='无法核实相邻同步的取源状态，不暂缓告警'):
    if not ok:
        raise RuntimeError(message)


def identity():
    env = os.environ
    require(scheduled_first_attempt() and env.get('GITHUB_REPOSITORY') == REPOSITORY
            and env.get('GITHUB_REF') == 'refs/heads/main'
            and env.get('GITHUB_WORKFLOW_REF') == f'{REPOSITORY}/{WORKFLOW}@refs/heads/main'
            and re.fullmatch('[a-f0-9]{40}', env.get('GITHUB_SHA', ''))
            and env.get('GITHUB_WORKFLOW_SHA') == env['GITHUB_SHA']
            and all(re.fullmatch('[1-9][0-9]*', env.get(k, '')) for k in ('GITHUB_RUN_ID', 'GITHUB_RUN_NUMBER')))
    return {'id': int(env['GITHUB_RUN_ID']), 'number': int(env['GITHUB_RUN_NUMBER']), 'sha': env['GITHUB_SHA']}


def detect():
    try:
        sync_content.main()
    except TransientExhausted as error:
        if (not scheduled_first_attempt() or error.attempts != 3 or error.source not in ('cnb-content', 'github-engine')
                or error.operation not in ('ls-remote', 'fetch')):
            raise
        run = identity()
        # 此时尚未决定能否暂缓。既不写 changed=false，也不产生可发布的引用。
        print(str(error), file=sys.stderr)
        with EVIDENCE.open('x', encoding='utf-8') as stream:
            json.dump({'format': 1, 'run': run, 'source': error.source, 'operation': error.operation,
                       'attempts': error.attempts, 'diagnostic': error.last_diagnostic}, stream, ensure_ascii=False)
        require(os.environ.get('GITHUB_OUTPUT'))
        sync_content.write_outputs({'network_exhausted': True})


def actions(path):
    # 令牌只注入判定步骤，只请求固定 API；不跟随重定向，不把响应正文写进日志。
    token = os.environ.get('ACTIONS_READ_TOKEN')
    require(token)
    client = HTTPSConnection('api.github.com', timeout=15)
    try:
        client.request('GET', f'/repos/{REPOSITORY}/actions/{path}', headers={
            'Authorization': 'Bearer '+token, 'User-Agent': 'gakumas-web-sync',
            'Accept': 'application/vnd.github+json', 'Cache-Control': 'no-cache'})
        response = client.getresponse()
        require(response.status == 200, f'读取同步状态 HTTP {response.status}，不暂缓告警')
        body = response.read(1024*1024+1)
        require(len(body) <= 1024*1024)
        return json.loads(body)
    except (HTTPException, OSError, ValueError):
        raise RuntimeError('同步状态读取失败，不暂缓告警') from None
    finally:
        client.close()


def previous_success(run):
    # 只接受相邻编号的正向成功证据。不能把缺失的缓存、制品或“绿色但暂缓”当成恢复。
    rows = actions('workflows/content.yml/runs?per_page=2')['workflow_runs']
    require(len(rows) == 2)
    current, previous = rows
    for row in rows:
        require(row['repository']['full_name'] == row['head_repository']['full_name'] == REPOSITORY
                and row['path'] == WORKFLOW and row['head_branch'] == 'main' and row['run_attempt'] == 1
                and re.fullmatch('[a-f0-9]{40}', row['head_sha']) and type(row['id']) is int and row['id'] > 0)
    require(current['id'] == run['id'] and current['head_sha'] == run['sha']
            and current['event'] == 'schedule' and current['status'] == 'in_progress'
            and current['workflow_id'] == previous['workflow_id'] and current['id'] != previous['id']
            and current['run_number'] == run['number'] == previous['run_number'] + 1
            and previous['event'] in ('schedule', 'workflow_dispatch') and previous['status'] == 'completed')
    start = datetime.fromisoformat(current['run_started_at'])
    end = datetime.fromisoformat(previous['updated_at'])
    now = datetime.now(timezone.utc)
    require(end <= start <= now <= end + MAX_AGE)
    jobs = actions(f"runs/{previous['id']}/attempts/1/jobs?per_page=100")
    require(jobs['total_count'] == len(jobs['jobs']))
    found = [job for job in jobs['jobs'] if job['name'] == 'detect']
    require(len(found) == 1)
    job = found[0]
    require(job['run_id'] == previous['id'] and job['run_attempt'] == 1
            and job['head_sha'] == previous['head_sha'] and job['head_branch'] == 'main'
            and job['status'] == 'completed' and job['conclusion'] == 'success')
    markers = [s for s in job['steps'] if s['name'] in (RESET, DEFER)]
    require(len(markers) == 2 and all(s['status'] == 'completed' for s in markers))
    outcomes = {s['name']: s['conclusion'] for s in markers}
    require(outcomes == {RESET: 'success', DEFER: 'skipped'},
            f"上轮 #{previous['run_number']} 已暂缓或未确认取源成功，本轮失败告警")
    confirmed = next(s['completed_at'] for s in markers if s['name'] == RESET)
    require(now - MAX_AGE <= datetime.fromisoformat(confirmed) <= end)
    return {'id': previous['id'], 'number': previous['run_number'], 'sha': previous['head_sha'],
            'job': job['id'], 'confirmed_at': confirmed}


def authorize():
    run = identity()
    record = json.loads(EVIDENCE.read_bytes())
    require(record['run'] == run and record['attempts'] == 3)
    record.update(state='deferred', workflow=WORKFLOW, repository=REPOSITORY, previous=previous_success(run))
    EVIDENCE.write_text(json.dumps(record, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def confirm():
    record = json.loads(EVIDENCE.read_bytes())
    artifact = os.environ.get('EVIDENCE_ID', '')
    digest = os.environ.get('EVIDENCE_DIGEST', '')
    require(record['run'] == identity() and record['state'] == 'deferred'
            and re.fullmatch('[1-9][0-9]*', artifact) and re.fullmatch('(?:sha256:)?[a-f0-9]{64}', digest),
            '未确认取源证据上传，不能暂缓')
    link = f"https://github.com/{REPOSITORY}/actions/runs/{record['run']['id']}/artifacts/{artifact}"
    message = (f"deferred：{record['source']} {record['operation']} 三次瞬态失败，未确认是否有更新，"
               f"跳过发布。上轮 #{record['previous']['number']} 取源成功；下轮重新探测，连续失败将告警。")
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
        stream.write(f"### {message}\n\n[取源证据]({link}) · SHA-256 `{digest}`\n")
    print('::notice::'+message)
    print(json.dumps({'state': 'deferred', 'artifact': artifact}))


if __name__ == '__main__':
    {'--check-site': detect, '--authorize': authorize, '--confirm': confirm}[sys.argv[1]]()
