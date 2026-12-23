#!/usr/bin/python3 -I
"""Read storage and swap counters for the currently running pair without loading models."""
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from swarm import MUSE_ID, NEMO, WORKER_ID


def counters(pid):
    proc = Path('/proc') / str(pid)
    result = {}
    for entry in ('io', 'status'):
        for line in (proc / entry).read_text().splitlines():
            name, _, value = line.partition(':')
            if name in ('read_bytes', 'write_bytes', 'cancelled_write_bytes', 'VmSwap'):
                result['swap_kib' if name == 'VmSwap' else name] = int(value.split()[0])
    return result


def engine(name):
    info, = json.loads(subprocess.check_output(['podman', 'container', 'inspect', name]))
    pid = info['State']['Pid']
    if not info['State']['Running'] or not pid:
        raise RuntimeError(f'{name} is stopped')
    proc = Path('/proc') / str(pid)
    group = (proc / 'cgroup').read_text().split('0::', 1)[1].strip()
    cg = Path('/sys/fs/cgroup') / group.lstrip('/')
    log = info['HostConfig']['LogConfig']
    mounts = {}
    for line in (proc / 'mountinfo').read_text().splitlines():
        fields = line.split()
        if fields[4] in ('/', '/models', '/tmp', '/var/tmp', '/run', '/dev/shm'):
            mounts[fields[4]] = dict(mode=fields[5].split(',')[0], fs=fields[fields.index('-') + 1])
    # libosmos launches a separate GPU engine under its HTTP process.
    pids = (cg / 'cgroup.procs').read_text().split()
    writes = [counters(p).get('write_bytes') for p in pids]
    return dict(pid=pid, engine=counters(pid), monitor=counters(info['State']['ConmonPid']),
                processes=len(pids), process_write_bytes=writes,
                swap_bytes={key: (cg / ('memory.swap.' + key)).read_text().strip()
                            for key in ('max', 'current', 'peak')},
                mounts=mounts, log_driver=log['Type'],
                log_bytes=Path(log['Path']).stat().st_size if log.get('Path') and
                Path(log['Path']).is_file() else None)


def report():
    zram = {}
    swaps = [line.split()[0] for line in Path('/proc/swaps').read_text().splitlines()[1:]]
    for device in swaps:
        if device.startswith('/dev/zram'):
            block = Path('/sys/block') / Path(device).name
            zram[device] = {key: (block / key).read_text().strip()
                            for key in ('backing_dev', 'bd_stat') if (block / key).exists()}
    muse = 'ai-box-llama-' + MUSE_ID
    running = subprocess.check_output(['podman', 'ps', '--format={{.Names}}'], text=True).split()
    worker = {'muse': engine(muse)} if muse in running else {'gufo': engine('ai-box-gufo-' + WORKER_ID)}
    return dict(swap_devices=swaps, zram=zram, **worker, coordinator=engine('ai-box-gufo-' + NEMO))


if __name__ == '__main__':
    try:
        print(json.dumps(report(), indent=2))
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Check that both engines are running under this account. {exc}')
