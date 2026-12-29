"""分别核对引擎舞台 CSV 预检失败和完整审计回归，供相同定时候选去重。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from contest_baseline_contract import COMMIT, HASH, STAGE_ID, canonical, read_baseline_snapshot
from contest_engine_tables import valid_quarantine_report
from content_contract import validate_manifest

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = Path('local/engine-block-receipt.json')
KEY_PREFIX = 'contest-engine-stage-block-v1-'
PACKAGES = ('catalog', 'effects', 'abilities', 'progression')
STAGE_CSV = 'packages/gakumas-data/csv/stages.csv'
STAGE_RECEIPT = Path('local/stage-column-receipt.json')


def scheduled_first_attempt():
    return os.environ.get('GITHUB_EVENT_NAME') == 'schedule' and os.environ.get('GITHUB_RUN_ATTEMPT') == '1'


def digest(raw):
    return sha256(raw).hexdigest()


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def receipt_key(source, plan, engine_commit, release_sha, channel_sha, web_commit):
    lock = plan.get('lock')
    selected = plan.get('selected_commit')
    if (not all(matches(COMMIT, value) for value in (engine_commit, selected, web_commit))
            or not all(matches(HASH, value) for value in (release_sha, channel_sha))
            or plan.get('status') != 'candidate' or plan.get('candidate_commit') != selected
            or plan.get('base_commit') != engine_commit or selected == engine_commit
            or not isinstance(lock, dict) or lock.get('commit') != selected):
        return ''
    return KEY_PREFIX + digest(canonical({
        'source': source, 'candidate_lock': lock, 'deployed_engine': engine_commit,
        'release_sha256': release_sha, 'channel_sha256': channel_sha, 'web_commit': web_commit,
    }))


def failed_ready_stages(audit, ready_ids):
    checks, pending, expected = (audit[name] for name in ('stageChecks', 'pendingStages', 'expectedStageIds'))
    if not all(isinstance(rows, list) for rows in (checks, pending, expected)):
        return []
    if any(type(row.get('supported')) is not bool for row in checks):
        return []
    actual = [row['id'] for row in checks + pending]
    if (not all(matches(STAGE_ID, id) for id in actual + expected)
            or len(actual) != len(set(actual)) or len(expected) != len(set(expected))
            or set(actual) != set(expected) or any(row['id'] in ready_ids for row in pending)):
        return []
    if any(not row['reasons'] or set(row['reasons']) - {'missing_stage_reference', 'missing_engine_stage'}
           for row in pending):
        return []
    failed = [row for row in checks if not row['supported']]
    if any(row['reason'] != 'unsupported_stage' or row['id'] not in ready_ids for row in failed):
        return []
    summary = audit['summary']
    counts = [summary[field] for field in ('total', 'supported', 'unsupported', 'newUnsupported', 'stageFailures')]
    if any(type(count) is not int or count < 0 for count in counts):
        return []
    total, supported, unsupported, new_unsupported, stage_failures = counts
    if (not valid_quarantine_report(audit) or not isinstance(audit['unsupported'], list)
            or not total or total != supported + unsupported + summary['quarantined']
            or unsupported != len(audit['unsupported']) or new_unsupported or audit['newUnsupported'] != []
            or stage_failures != len(failed)):
        return []
    return sorted(row['id'] for row in failed)


def read_json(path):
    return json.loads(path.read_bytes())


def stage_column_failure(root, plan):
    from contest_engine_tables import StageColumnError, parse_csv
    from update_contest_engine import cached_snapshot

    files = plan['lock']['files']
    if STAGE_CSV not in files or 'packages/gakumas-data/json/stages.json' in files:
        return
    # inspect 已固定并核对所有文件。这里只读同一 Git 对象，不重新解析 HEAD。
    commit = plan['selected_commit']
    raw = cached_snapshot(root/'local/engine-source-cache', commit)[STAGE_CSV]
    if digest(raw) != files[STAGE_CSV]:
        raise ValueError('预检舞台文件与候选来源锁不一致')
    try:
        parse_csv(raw, table='stages')
    except StageColumnError as error:
        if not error.record.isascii() or not error.record.isdigit() or len(error.record) > 20:
            raise
        return {'kind': 'stage_csv_columns', 'commit': commit, 'sha256': digest(raw),
                'record': error.record, 'expected': error.expected, 'actual': error.actual}


def stage_receipt_key(candidate_key, failure):
    if not failure or not candidate_key.startswith(KEY_PREFIX) or not matches(HASH, candidate_key[len(KEY_PREFIX):]):
        return ''
    return 'contest-stage-columns-v1-' + digest(canonical([candidate_key, failure]))


def preflight_stage(root, key, candidate_key, cache_hit):
    from sync_content import write_outputs

    if not scheduled_first_attempt():
        return
    failure = stage_column_failure(root, read_json(root/'local/content-source/engine-update.json'))
    if not failure:
        return
    if not key or stage_receipt_key(candidate_key, failure) != key:
        raise ValueError('舞台列数错误与本次固定输入不一致')
    path = root/STAGE_RECEIPT
    proof = {'key': key, 'failure': failure}
    run_id = os.environ['GITHUB_RUN_ID']
    reason = f"舞台 CSV 记录 {failure['record']} 列数异常：预期 {failure['expected']}，实际 {failure['actual']}"
    if cache_hit and not path.is_symlink() and path.is_file() and path.stat().st_size <= 4096:
        try:
            prior = read_json(path)
            first = prior.get('run_id') if isinstance(prior, dict) else None
            if (isinstance(first, str) and first.isascii() and first.isdigit() and 0 < int(first) < int(run_id)
                    and canonical(prior) == canonical({**proof, 'run_id': first})):
                url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{first}/attempts/1"
                with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
                    output.write(f'固定输入未变，预检再次确认{reason}。跳过重复构建，未发布，保留线上版本。[首次失败]({url})\n')
                write_outputs({'blocked': True})
                return
        except (OSError, ValueError):
            print('舞台列数失败收据不可用，本次预检仍按失败处理。')
    # 已恢复的文件不能成为写入目标；缺失或损坏的证据不能使本轮通过。
    if not cache_hit and run_id.isascii() and run_id.isdigit():
        with path.open('xb') as output:
            output.write(canonical({**proof, 'run_id': run_id}) + b'\n')
        write_outputs({'recorded': True})
    raise ValueError(reason)


def record_receipt(root, expected_key, web_commit, run_id):
    from sync_content import validate_source

    fixed = root/'local/content-source'
    update = root/'local/engine-update'
    content = root/'dist/content'
    source = validate_source(read_json(fixed/'pages-source.json'))
    plan = read_json(fixed/'engine-update.json')
    report = read_json(update/'report.json')
    if (report.get('state') != 'blocked' or report.get('updated') is not False
            or report.get('applied') is not False or report.get('failedStep') != 'audit'
            or type(report.get('exitCode')) is not int or report['exitCode'] != 1 or report.get('plan') != plan):
        return

    baseline_path = root/'local/contest-baseline/baseline.json'
    baseline = read_baseline_snapshot(baseline_path)
    key = receipt_key(source, plan, baseline['engine_commit'], baseline['release_sha256'],
                      baseline['channel_sha256'], web_commit)
    if (not key or key != expected_key or baseline['state'] != 'ready'
            or baseline['content_manifest_sha256'] != source['manifest_sha256']):
        return

    audit = read_json(update/'audit.json')
    if (type(audit.get('format')) is not int or audit['format'] != 1 or audit.get('state') != 'blocked'
            or audit.get('candidatePoolChecked') is not True or audit['deployedBaseline'] != baseline
            or audit['baseline_snapshot_sha256'] != digest(baseline_path.read_bytes())
            or audit['baselineReadyStageIds'] != baseline['readyStageIds']
            or audit['engine']['commit'] != plan['selected_commit']
            or read_json(update/'candidate/tools/contest-engine-source.json') != plan['lock']):
        return
    failed = failed_ready_stages(audit, baseline['readyStageIds'])
    if not failed or not run_id.isascii() or not run_id.isdigit():
        return

    manifest_name = 'releases/' + source['version'] + '/manifest.json'
    channel = read_json(content/'channel.json')
    manifest_bytes = (content/manifest_name).read_bytes()
    if (read_json(content/'publication.json') != source or channel['manifest'] != manifest_name
            or channel['version'] != source['version'] or channel['sha256'] != source['manifest_sha256']
            or digest(manifest_bytes) != source['manifest_sha256'] or audit['contentVersion'] != source['version']
            or read_json(root/'dist/release.json')['source_commit'] != web_commit):
        return
    manifest = validate_manifest(manifest_bytes, source['version'])
    packages = audit['packages']
    if (set(packages) != set(PACKAGES)
            or any(packages[name]['sha256'] != manifest['files'][name + '.json']['sha256'] for name in PACKAGES)):
        return

    receipt = {'key': key, 'run_id': run_id, 'stage_ids': failed}
    (root/RECEIPT).write_bytes(canonical(receipt) + b'\n')
    return receipt


def restored_receipt(path, expected_key):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        return
    receipt = read_json(path)
    if not isinstance(receipt, dict) or set(receipt) != {'key', 'run_id', 'stage_ids'}:
        return
    run_id, ids = receipt['run_id'], receipt['stage_ids']
    if (not expected_key.startswith(KEY_PREFIX) or not matches(HASH, expected_key[len(KEY_PREFIX):])
            or receipt['key'] != expected_key or not isinstance(run_id, str) or not run_id.isascii() or not run_id.isdigit()
            or not isinstance(ids, list) or not ids or not all(matches(STAGE_ID, id) for id in ids)
            or len(ids) != len(set(ids))):
        return
    return receipt


def main():
    from sync_content import write_outputs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('check', 'record', 'preflight-stage'))
    parser.add_argument('--key', required=True)
    parser.add_argument('--candidate-key')
    parser.add_argument('--cache-hit', action='store_true')
    args = parser.parse_args()
    if not scheduled_first_attempt():
        return
    # 与可选审计缓存不同，预检本身的失败必须传递给工作流。
    if args.mode == 'preflight-stage':
        preflight_stage(ROOT, args.key, args.candidate_key, args.cache_hit)
        return
    try:
        if args.mode == 'record':
            receipt = record_receipt(ROOT, args.key, os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID'])
            if receipt:
                write_outputs({'recorded': True})
            return
        receipt = restored_receipt(ROOT/RECEIPT, args.key)
        if receipt:
            run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{receipt['run_id']}/attempts/1"
            stages = '、'.join(f'`{id}`' for id in receipt['stage_ids'])
            summary = f'相同引擎候选已被阻止，本次定时同步保留线上版本。[原审计]({run_url})\n\n回归舞台 {stages}\n'
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
                output.write(summary)
            write_outputs({'blocked': True})
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        print('无法核对引擎回归收据，沿用常规发布流程。')


if __name__ == '__main__':
    main()
