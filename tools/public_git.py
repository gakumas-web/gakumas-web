"""匿名读取公开 Git 来源；只有可确认的瞬态网络失败允许有限重试。"""
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


FETCH_BUDGET = 300
FETCH_TIMEOUT = 120
REF_BUDGET = 90
REF_TIMEOUT = 25
LOCAL_TIMEOUT = 30
BACKOFF = (2, 4)
_selection_deadline = ContextVar('public_git_selection_deadline', default=None)
_SOURCES = {
    'https://cnb.cool/birdnest_333/gakumas-data.git': 'cnb-content',
    'https://github.com/gakumas-tools/gakumas-tools.git': 'github-engine',
}


class TransientExhausted(RuntimeError):
    """仅表示三轮网络访问均已确认瞬态失败，不包括总预算或本地步骤耗尽。"""

    def __init__(self, source, operation, attempts, last_diagnostic):
        self.source = source if source in _SOURCES.values() else 'other'
        self.operation = operation if operation in ('ls-remote', 'fetch') else 'other'
        self.attempts = attempts
        self.last_diagnostic = last_diagnostic
        super().__init__(f'公开 Git {self.source} {self.operation} 连续 {attempts:d} 次瞬态失败，重试次数耗尽')


class _Transient(RuntimeError):
    pass


# 只接受完整的传输诊断。即使包含超时字样，未知附加行、认证和校验失败也不重试。
_TRANSPORT = re.compile(
    rb"(?:fatal: unable to access 'https://[^'\r\n]+': )?"
    rb"(?:The requested URL returned error: (?:408|429|500|502|503|504)"
    rb"|Could not resolve host: [a-z0-9.-]+"
    rb"|Failed to connect to [a-z0-9.-]+ port \d+(?: after \d+ ms)?: "
    rb"(?:Connection timed out|Couldn't connect to server)"
    rb"|(?:Operation|Connection) timed out(?: after \d+ (?:ms|milliseconds)(?: with \d+ out of \d+ bytes received)?)?"
    rb"|Recv failure: Connection reset by peer|Empty reply from server"
    rb"|error: RPC failed; curl 56 Recv failure: Connection reset by peer"
    rb"|error: RPC failed; curl 92 HTTP/2 stream \d+ was not closed cleanly: INTERNAL_ERROR \(err 2\))",
    re.I,
)


def _network_failure(stderr, timed_out):
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines and timed_out:
        return '超时'
    # 只认明确传输错误后 Git 自身的断流尾句，不把单独的 EOF 或对象校验错误算作网络故障。
    if lines and lines[0].startswith(b'error: RPC failed; curl ') and lines[1:] in (
            [b'fatal: expected flush after ref listing'], [b'fatal: early EOF']):
        lines = lines[:1]
    if lines and all(_TRANSPORT.fullmatch(line) for line in lines):
        if len(lines) == 1:
            status = re.search(rb'returned error: (\d{3})$', lines[0], re.I)
            if status:
                return 'HTTP ' + status[1].decode('ascii')
        return '瞬态传输错误'
    return None


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError('公开 Git 操作总预算耗尽')
    return remaining


def _run(root, args, deadline, limit, input=None, *, source='other', attempt=1):
    operation = args[0]
    network = operation in ('ls-remote', 'fetch')
    stage = operation
    if operation == 'fetch':
        stage += '（批量对象）' if '--no-write-fetch-head' in args else '（固定提交）'
    # 不继承调用环境中的 Git 配置、跟踪输出或仓库路径。只对本次子进程生效。
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(LC_ALL='C', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
               GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false',
               GIT_ALLOW_PROTOCOL='https' if network else '', GIT_NO_LAZY_FETCH='1',
               GIT_NO_REPLACE_OBJECTS='1', HOME=os.devnull)
    cmd = ['git', '-c', 'credential.helper=', '-c', 'http.extraHeader=', *args]
    start = time.monotonic()
    end = min(deadline, start + limit)
    diagnostic = f'公开 Git {source} {stage} 第 {attempt} 次（时限 {max(0, end-start):.2f} 秒）'
    if start >= deadline:
        raise RuntimeError(f'{diagnostic} 总预算耗尽')
    try:
        process = subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=os.name == 'posix')
    except (OSError, ValueError):
        raise RuntimeError(f'{diagnostic} 启动失败') from None
    timed_out = False
    with process:
        try:
            stdout, stderr = process.communicate(input=input, timeout=max(0, end - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            timed_out = True
            stderr = error.stderr or b''
            # Git 的远程助手也可能持有管道；先停止整个组，再回收直接子进程。
            try:
                if os.name == 'posix':
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.wait()
    # 若本次等待被总预算截短，不能把预算耗尽冒充一次完整的网络超时。
    if time.monotonic() >= deadline or (timed_out and end == deadline):
        raise RuntimeError(f'{diagnostic} 总预算耗尽')
    if timed_out or process.returncode:
        reason = _network_failure(stderr, timed_out) if network else None
        if reason:
            raise _Transient(f'{diagnostic} 失败：{reason}')
        reason = '超时' if timed_out else '未确认可重试的错误'
        raise RuntimeError(f'{diagnostic} 失败：{reason}，退出码 {process.returncode}，不重试')
    return stdout


def _retry(source, operation, attempt, deadline, message):
    if time.monotonic() >= deadline:
        raise RuntimeError(message + '，总预算耗尽') from None
    if attempt == len(BACKOFF) + 1:
        print(message, file=sys.stderr, flush=True)
        raise TransientExhausted(source, operation, attempt, message) from None
    delay = BACKOFF[attempt - 1]
    if deadline - time.monotonic() <= delay:
        raise RuntimeError(message + '，总预算不足以退避') from None
    print(f'{message}，{delay} 秒后重试', file=sys.stderr, flush=True)
    time.sleep(delay)


def _check_repository(repository):
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+/[A-Za-z0-9._/-]+', repository):
        raise ValueError('公开 Git 仓库须使用无凭据的 HTTPS 地址')


def git(root, *args, input=None):
    if not args or args[0] not in ('init', 'show', 'ls-tree', 'cat-file', 'rev-parse', 'ls-remote',
                                    'pack-objects', 'index-pack'):
        raise ValueError('不支持的公开 Git 操作')
    if args[0] != 'ls-remote':
        deadline = _selection_deadline.get() or time.monotonic() + LOCAL_TIMEOUT
        return _run(root, args, deadline, LOCAL_TIMEOUT, input)
    if len(args) != 3 or not re.fullmatch(r'HEAD|refs/heads/[a-zA-Z0-9._/-]+', args[2]):
        raise ValueError('公开 Git 引用无效')
    _check_repository(args[1])
    source = _SOURCES.get(args[1], 'other')
    deadline = time.monotonic() + REF_BUDGET
    # 即使从已有工作树调用，也不继承该仓库的 URL 改写、认证头等本地配置。
    with TemporaryDirectory(prefix='public-ref-', dir=root) as repo:
        _run(repo, ('init', '--quiet'), deadline, LOCAL_TIMEOUT, source=source)
        for attempt in range(1, len(BACKOFF) + 2):
            try:
                return _run(repo, args, deadline, REF_TIMEOUT, source=source, attempt=attempt)
            except _Transient as error:
                _retry(source, 'ls-remote', attempt, deadline, str(error))


def _fetch(repo, repository, revision, blobs, deadline, source, attempt):
    # 树和对象属于一次网络尝试，第二段不能重新获得完整的单次时限。
    attempt_end = time.monotonic() + FETCH_TIMEOUT
    options = ('--filter=blob:none',) if blobs is not None else ()
    _run(repo, ('fetch', '--quiet', '--no-tags', '--depth=1', *options, repository, revision),
         deadline, FETCH_TIMEOUT, source=source, attempt=attempt)
    head = _run(repo, ('rev-parse', '--verify', 'FETCH_HEAD^{commit}'), deadline, LOCAL_TIMEOUT,
                source=source, attempt=attempt)
    if head.strip() != revision.encode('ascii'):
        raise RuntimeError('公开 Git FETCH_HEAD 与固定提交不一致')
    if blobs is None:
        return
    # 树遍历中的本地 Git 命令也受同一总预算限制，不能触发隐式补取。
    token = _selection_deadline.set(min(attempt_end, deadline))
    try:
        selected = list(blobs(repo, revision))
    except (_Transient, TransientExhausted):
        raise RuntimeError(f'公开 Git {source} fetch 第 {attempt} 次本地对象选择失败') from None
    finally:
        _selection_deadline.reset(token)
    _remaining(deadline)
    remaining = attempt_end - time.monotonic()
    if remaining <= 0:
        raise RuntimeError(f'公开 Git {source} fetch 第 {attempt} 次本地对象选择超时，不重试')
    if not all(isinstance(oid, str) and re.fullmatch('[0-9a-f]{40}', oid) for oid in selected):
        raise ValueError('公开 Git 对象编号无效')
    if selected:
        _run(repo, ('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', repository,
                    *dict.fromkeys(selected)), deadline, remaining, source=source, attempt=attempt)
    _remaining(deadline)


@contextmanager
def fetched(parent, repository, revision, *, blobs=None, deadline=None):
    """每次尝试单独初始化，核对提交后才交给调用方；调用方失败不得触发重取。"""
    _check_repository(repository)
    source = _SOURCES.get(repository, 'other')
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('公开 Git 提交无效')
    limit = time.monotonic() + FETCH_BUDGET
    deadline = limit if deadline is None else min(deadline, limit)
    Path(parent).mkdir(parents=True, exist_ok=True)
    for attempt in range(1, len(BACKOFF) + 2):
        _remaining(deadline)
        with TemporaryDirectory(prefix='public-git-', dir=parent) as directory:
            repo = Path(directory)
            _run(repo, ('init', '--quiet'), deadline, LOCAL_TIMEOUT, source=source, attempt=attempt)
            try:
                _fetch(repo, repository, revision, blobs, deadline, source, attempt)
            except _Transient as error:
                reason = str(error)
            else:
                yield repo
                return
        _retry(source, 'fetch', attempt, deadline, reason)
