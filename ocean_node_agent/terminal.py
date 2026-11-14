"""Node-owned PTYs outlive browser connections; output stays in a bounded RAM ring."""
import base64
import errno
import fcntl
import os
import pty
import select
import time
import struct
import subprocess
import termios
import threading

from .errors import require

LIMIT = 2 * 1024 * 1024


class Terminal:
    def __init__(self, argv):
        master, slave = pty.openpty()
        self.fd = master
        os.set_blocking(master, False)
        self.lock = threading.RLock()
        self.buffer = bytearray()
        self.end = 0
        self.closed = False
        self._size(slave, 120, 32)
        try:
            self.process = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                            start_new_session=True, close_fds=True)
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    @staticmethod
    def _size(fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def _read(self):
        try:
            while not self.closed:
                try:
                    if not select.select([self.fd], [], [], 1)[0]:
                        continue
                    with self.lock:
                        if self.closed:
                            break
                        chunk = os.read(self.fd, 16384)
                except OSError as error:
                    if error.errno in (errno.EIO, errno.EBADF):
                        break
                    if error.errno == errno.EAGAIN:
                        continue
                    raise
                if not chunk:
                    break
                with self.lock:
                    self.end += len(chunk)
                    self.buffer.extend(chunk)
                    if len(self.buffer) > LIMIT:
                        del self.buffer[:-LIMIT]
        finally:
            self.process.wait()

    def read(self, offset):
        with self.lock:
            start = self.end - len(self.buffer)
            actual = max(offset, start)
            require(actual <= self.end, 'InvalidTerminalOffset', 400)
            chunk = bytes(self.buffer[actual-start:actual-start+32768])
            return {'output': base64.b64encode(chunk).decode(), 'start_offset': actual,
                    'next_offset': actual + len(chunk), 'truncated': offset < start,
                    'alive': self.process.poll() is None}

    def write(self, data):
        with self.lock:
            require(not self.closed and self.process.poll() is None, 'TerminalExited')
            # Input is bounded by validation and handed to the persistent PTY once.
            count = 0
            deadline = time.monotonic() + 2
            while count < len(data):
                require(time.monotonic() < deadline, 'TerminalInputUnconfirmed')
                if select.select([], [self.fd], [], 0.1)[1]:
                    try:
                        count += os.write(self.fd, data[count:])
                    except BlockingIOError:
                        continue

    def resize(self, cols, rows):
        with self.lock:
            require(not self.closed, 'TerminalExited')
            self._size(self.fd, cols, rows)

    def close(self):
        # Called only after Docker confirms stop; browser detach never calls this.
        with self.lock:
            if self.closed:
                return
            self.closed = True
            os.close(self.fd)
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=5)


class Terminals:
    def __init__(self):
        self.items = {}

    def start(self, key, argv):
        require(key not in self.items, 'TerminalAlreadyExists')
        self.items[key] = Terminal(argv)

    def get(self, key):
        require(key in self.items, 'TerminalUnavailable')
        return self.items[key]

    def close(self, key):
        terminal = self.items.pop(key, None)
        if terminal:
            terminal.close()
