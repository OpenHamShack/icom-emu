"""FIFO transport for emulator tests on hosts that disallow local sockets.

Only the test harness uses this module. The engine and a firmware port do not.
"""
import json
import os
import select
import socket
import time
from pathlib import Path

class Endpoint:
    def __init__(self, path):
        self.path = Path(path)
        for suffix in ('.in', '.out'):
            os.mkfifo(str(self.path)+suffix)
        self.tx = os.open(str(self.path)+'.in', os.O_RDWR|os.O_NONBLOCK)
        self.rx = os.open(str(self.path)+'.out', os.O_RDWR|os.O_NONBLOCK)
        self.timeout = 30

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        view = memoryview(data)
        deadline = time.monotonic()+self.timeout
        while view:
            if time.monotonic()>deadline:
                raise socket.timeout('FIFO write timeout')
            if select.select([], [self.tx], [], 0.2)[1]:
                try:
                    view = view[os.write(self.tx, view):]
                except BlockingIOError:
                    pass

    send = sendall

    def recv(self, count):
        if not select.select([self.rx], [], [], self.timeout)[0]:
            raise socket.timeout('FIFO read timeout')
        return os.read(self.rx, count)

    def close(self):
        os.close(self.tx)
        os.close(self.rx)

class Qmp:
    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.buffer = b''
        self.line()
        self.cmd('qmp_capabilities')

    def line(self):
        while b'\n' not in self.buffer:
            self.buffer += self.endpoint.recv(65536)
        line, self.buffer = self.buffer.split(b'\n', 1)
        return json.loads(line)

    def cmd(self, execute, **arguments):
        self.endpoint.sendall(json.dumps({'execute':execute, 'arguments':arguments}).encode()+b'\n')
        while True:
            reply = self.line()
            if 'return' in reply or 'error' in reply:
                return reply
