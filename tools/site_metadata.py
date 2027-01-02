"""只重试 Pages 小清单的瞬态读取故障，不参与 Git 跨轮暂缓。"""
from http.client import IncompleteRead, RemoteDisconnected
from socket import EAI_AGAIN, gaierror
from ssl import SSLEOFError
import sys
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def read_metadata(url):
    request = Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'gakumas-content-sync'})
    for delay in (2, 4, None):
        try:
            with urlopen(request, timeout=20) as response:
                data = response.read(65537)
                if len(data) > 65536:
                    raise ValueError('线上清单超过 64 KiB')
                if response.length:
                    raise IncompleteRead(data, response.length)
                return data
        except (OSError, IncompleteRead) as error:
            if isinstance(error, HTTPError):
                error.close()
                if error.code not in (408, 500, 502, 503, 504) or (error.headers or {}).get('Retry-After'):
                    raise
            else:
                reason = error.reason if isinstance(error, URLError) else error
                if not (isinstance(reason, (TimeoutError, ConnectionResetError, RemoteDisconnected,
                                            SSLEOFError, IncompleteRead))
                        or isinstance(reason, gaierror) and reason.errno == EAI_AGAIN):
                    raise
            if delay is None:
                raise
            print(f'线上清单读取遇到瞬态错误，{delay} 秒后重试。', file=sys.stderr)
            sleep(delay)
