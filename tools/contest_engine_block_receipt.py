"""记录已完整审计的引擎舞台回归，供相同定时候选去重。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from contest_baseline_contract import COMMIT, HASH, STAGE_ID, canonical, read_baseline_snapshot
from content_contract import validate_manifest

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = Path('local/engine-block-receipt.json')
KEY_PREFIX = 'contest-engine-stage-block-v1-'
PACKAGES = ('catalog', 'effects', 'abilities', 'progression')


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
    if (not isinstance(audit['unsupported'], list) or not total or total != supported + unsupported
            or unsupported != len(audit['unsupported']) or new_unsupported or audit['newUnsupported'] != []
            or stage_failures != len(failed)):
        return []
    return sorted(row['id'] for row in failed)


def read_json(path):
    return json.loads(path.read_bytes())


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
    parser.add_argument('mode', choices=('check', 'record'))
    parser.add_argument('--key', required=True)
    args = parser.parse_args()
    if not scheduled_first_attempt():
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
