"""Review-only network guard, installed before any application import."""
import atexit
import json
import os
from pathlib import Path
import socket
import smtplib
import threading

class ReviewNetworkBlocked(BaseException):
    pass

installed = False
attempts = []
allowed_local_listeners = set()
lock = threading.Lock()


def install():
    global installed
    if installed:
        return
    installed = True
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_listen = socket.socket.listen
    real_getaddrinfo = socket.getaddrinfo
    loopback = {'127.0.0.1', '::1', 'localhost'}

    def block(kind, target=''):
        with lock:
            attempts.append({'kind': kind, 'target': str(target)[:200]})
        raise ReviewNetworkBlocked(f'Review offline guard: {kind} {target}')

    def local_allowed(addr):
        return (isinstance(addr, tuple) and len(addr) >= 2
                and str(addr[0]) in loopback and addr[1] in allowed_local_listeners
                and addr[1] not in {8003, 7890, 7891, 9090, 1080, 10808})

    def listen(self, *args, **kwargs):
        result = real_listen(self, *args, **kwargs)
        address = self.getsockname()
        if isinstance(address, tuple) and address[0] in loopback:
            allowed_local_listeners.add(address[1])
        return result

    def connect(self, addr):
        if local_allowed(addr):
            return real_connect(self, addr)
        return block('socket.connect', addr)

    def connect_ex(self, addr):
        if local_allowed(addr):
            return real_connect_ex(self, addr)
        return block('socket.connect_ex', addr)

    def dns(host, *args, **kwargs):
        if str(host) in loopback:
            return real_getaddrinfo(host, *args, **kwargs)
        return block('DNS', host)

    def smtp(self, *args, **kwargs):
        return block('SMTP', kwargs.get('host', args[0] if args else ''))

    def curl(*args, **kwargs):
        return block('curl_cffi', kwargs.get('url', next((a for a in args if isinstance(a, str)), 'request')))

    socket.socket.listen = listen
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = dns
    smtplib.SMTP.connect = smtp
    smtplib.SMTP_SSL.connect = smtp
    from curl_cffi import requests
    for name in ('request', 'get', 'post', 'put', 'delete', 'patch', 'head', 'options'):
        if hasattr(requests, name):
            setattr(requests, name, curl)
        if hasattr(requests.Session, name):
            setattr(requests.Session, name, curl)
        if hasattr(requests.AsyncSession, name):
            setattr(requests.AsyncSession, name, curl)

    def finish():
        target = os.environ.get('REVIEW_GUARD_LOG')
        if target:
            path = Path(target)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Child processes use their own PID, so evidence is not overwritten.
            path = path.with_name(path.stem + f'-{os.getpid()}' + path.suffix)
            path.write_text(json.dumps({'pid': os.getpid(), 'attempts': attempts}, indent=2), encoding='utf-8')
    atexit.register(finish)
