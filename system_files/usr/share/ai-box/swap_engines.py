"""Run trusted foreground launchers from a private, prevalidated snapshot.

The router can only open a read end of a pre-created pipe. It cannot supply
commands, arguments or port numbers to the host. Only one engine runs at once.
"""
import errno
import os
from pathlib import Path
import select
import shlex
import signal
import stat
import subprocess
import sys
import threading


def commands(spec, model, port):
    result = {}
    for field in ('cmd', 'cmdStop'):
        if field not in spec:
            continue
        args = shlex.split(spec[field].replace('${PORT}', str(port)).replace('${MODEL_ID}', model))
        if not args or not args[0] or any('\0' in arg for arg in args):
            raise ValueError(f'Invalid {field} for {model}')
        result[field] = args
    return result


def run_engine(spec, pipe, stopped, env):
    # The container's cat exits on unload. Closing the writer in turn makes
    # cat exit on engine failure so the router can retry on the next request.
    reader = select.poll()
    reader.register(pipe, 0)  # POLLERR when the final reader disconnects.
    if reader.poll(0) or stopped.is_set():
        return
    with subprocess.Popen(spec['cmd'], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        while child.poll() is None and not stopped.is_set() and not reader.poll(250):
            pass
        if child.poll() is not None:
            return
        if 'cmdStop' in spec:
            args = [arg.replace('${PID}', str(child.pid)) for arg in spec['cmdStop']]
            try:
                subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=20, check=True)
            except (OSError, subprocess.SubprocessError):
                print('Engine stop command failed', file=sys.stderr)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=25)
            except subprocess.TimeoutExpired:
                child.kill()


def supervise(directory, launchers, models):
    env = {'HOME': str(Path.home()), 'PATH': '/usr/bin:/usr/sbin', 'AI_BOX_MODELS_DIR': str(models)}
    for name in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'):
        if name in os.environ:
            env[name] = os.environ[name]
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    while not stopped.is_set():
        for port, spec in launchers.items():
            # Nonblocking open succeeds only for a pipe with a waiting reader.
            try:
                fd = os.open(directory / port, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            except OSError as error:
                if error.errno == errno.ENXIO:
                    continue
                raise
            try:
                if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                    raise ValueError('Expected an engine control pipe')
                run_engine(spec, fd, stopped, env)
            finally:
                os.close(fd)
        stopped.wait(0.25)
