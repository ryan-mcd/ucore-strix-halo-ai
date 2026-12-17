"""Image-owned root commissioning. Account identities come only from root configuration."""
import argparse
import contextlib
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import resource
import secrets
import stat
import subprocess
import sys

CONFIG = Path('/etc/ai-box')
STATE = Path('/var/lib/ai-box')
MODEL_DIR = Path('/var/models')
LOCK = Path('/run/ai-box-provision.lock')
DRM = Path('/sys/class/drm')
DEVICES = Path('/dev/dri')
GROUPS = Path('/etc/group')
SUBIDS = Path('/etc')
SYSTEM_UNITS = Path('/etc/systemd/system')
ACCOUNT = re.compile(r'[a-z_][a-z0-9_-]{0,31}\Z')


def run(arguments, **kwargs):
    return subprocess.run(arguments, check=True, capture_output=True, text=True, **kwargs)


def regular_read(path, owner=0):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
            raise ValueError(f'Unsafe ownership or permissions: {path}')
        value = stream.read(1024 * 1024 + 1)
        if len(value) > 1024 * 1024:
            raise ValueError(f'File is too large: {path}')
        return value


@contextlib.contextmanager
def directory(path, uid=0, gid=0):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != uid:
            raise ValueError(f'Unexpected directory owner: {path}')
        os.fchmod(fd, 0o700)
        yield fd
    finally:
        os.close(fd)


def write_at(fd, name, value, uid=0, gid=0, mode=0o600):
    # All destination access is relative to an already-open directory, and
    # replacement is atomic. Account-controlled symlinks are never followed.
    if '/' in name:
        raise ValueError('Expected a filename')
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Refusing a non-regular destination: {name}')
    temporary = '.ai-box-' + secrets.token_hex(12)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         mode, dir_fd=fd)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            stream.write(value)
        os.rename(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


def serving_account(name):
    if not ACCOUNT.fullmatch(name):
        raise ValueError('Configure a valid Linux serving account name')
    service = pwd.getpwnam(name)
    if service.pw_uid == 0:
        raise ValueError('The serving account must be unprivileged')
    memberships = os.getgrouplist(service.pw_name, service.pw_gid)
    if any(grp.getgrgid(gid).gr_name in ('wheel', 'sudo', 'docker') or gid == 0 for gid in memberships):
        raise ValueError('The serving account must not have administrator or root-container groups')
    home = Path(service.pw_dir).resolve()
    if not home.is_dir() or home.stat().st_uid != service.pw_uid:
        raise ValueError(f'Account needs its own home directory: {service.pw_name}')
    return service


def configured_account():
    info = CONFIG.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('Account configuration must be in a root-owned directory')
    return serving_account(regular_read(CONFIG / 'serving-account').strip())


def prepare_model_storage(service):
    # Only an explicit administrator request may allocate the persistent store.
    # Never take ownership of a pre-existing path or descend into its contents.
    try:
        MODEL_DIR.mkdir(mode=0o700)
    except FileExistsError:
        info = MODEL_DIR.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != service.pw_uid
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError(f'Expected {MODEL_DIR} to be a private directory (0700) '
                             f'owned by {service.pw_name}. Existing path left unchanged.')
        return
    fd = os.open(MODEL_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
        os.fchown(fd, service.pw_uid, service.pw_gid)
    finally:
        os.close(fd)


def gpu_membership(service):
    groups = set()
    for node in DRM.glob('renderD*'):
        if (node / 'device/vendor').read_text().strip() != '0x1002':
            continue
        gid = (DEVICES / node.name).stat().st_gid
        group = grp.getgrgid(gid)
        if gid == 0 or group.gr_name in ('wheel', 'sudo', 'docker'):
            raise ValueError('Unsafe AMD render-device group')
        lines = GROUPS.read_text().splitlines()
        matches = [line.split(':') for line in lines if line.split(':')[0] == group.gr_name]
        if matches and any(int(row[2]) != gid for row in matches):
            raise ValueError('Conflicting render-group identity')
        if not matches:
            with GROUPS.open('a') as stream:
                stream.write(f'{group.gr_name}:x:{gid}:\n')
        groups.add(group.gr_name)
    if not groups:
        raise ValueError('No AMD render device found')
    existing = set(os.getgrouplist(service.pw_name, service.pw_gid))
    changed = any(grp.getgrnam(name).gr_gid not in existing for name in groups)
    if changed:
        run(['usermod', '-aG', ','.join(sorted(groups)), service.pw_name])
    return changed


def subordinate_ids(service):
    for name, flag in [('subuid', '--add-subuids'), ('subgid', '--add-subgids')]:
        path = SUBIDS / name
        rows = []
        for line in path.read_text().splitlines() if path.exists() else []:
            if line.strip() and not line.startswith('#'):
                owner, start, count = line.split(':')
                rows.append((owner, int(start), int(count)))
        aliases = {service.pw_name, str(service.pw_uid)}
        owned = [row for row in rows if row[0] in aliases]
        if owned:
            if not any(count >= 65536 for _, _, count in owned):
                raise ValueError(f'{name}: existing serving allocation is too small')
            if any(start < other_start + other_count and other_start < start + count
                   for _, start, count in owned
                   for other, other_start, other_count in rows if other not in aliases):
                raise ValueError(f'{name}: overlapping serving allocation')
            continue
        start = max([100000] + [first + count for _, first, count in rows])
        if start + 65536 >= 2**32:
            raise ValueError(f'{name}: no subordinate range available')
        run(['usermod', flag, f'{start}-{start + 65535}', service.pw_name])


def identity(service):
    return dict(schema=2, serving=service.pw_name,
                helper_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())


def preflight_failure(label, error):
    # Bound diagnostics and escape terminal controls.
    detail = (error.stderr or '').strip()[-4096:]
    detail = ''.join(char if char.isprintable() or char == '\n'
                     else repr(char)[1:-1] for char in detail)
    message = f'{label} (exit {error.returncode})'
    return ValueError(message + (f':\n{detail}' if detail else ': no stderr was returned'))


def rootless_preflight(service):
    runtime = f'/run/user/{service.pw_uid}'
    try:
        # runuser changes identity but retains the caller's directory, which
        # may be an inaccessible administrator home. Podman's namespace setup needs
        # a working directory accessible to the serving account.
        result = run(['runuser', '-u', service.pw_name, '--', 'env', f'XDG_RUNTIME_DIR={runtime}',
                      f'DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus', 'podman', 'info',
                      '--format', '{{.Host.Security.Rootless}}'], cwd=service.pw_dir)
    except subprocess.CalledProcessError as error:
        raise preflight_failure(f'Rootless Podman check failed for {service.pw_name}', error) from None
    if result.stdout.strip() != 'true':
        raise ValueError('Rootless Podman preflight failed')


def check_access(service):
    rootless_preflight(service)
    linger = run(['loginctl', 'show-user', service.pw_name, '--property=Linger', '--value'])
    if linger.stdout.strip() != 'yes':
        raise ValueError(f'Linger is disabled for {service.pw_name}')
    try:
        run(['runuser', '-u', service.pw_name, '--', '/usr/bin/ai-box', 'doctor'],
            cwd=service.pw_dir)
    except subprocess.CalledProcessError:
        raise ValueError(f'Host preflight failed; run ai-box doctor as {service.pw_name}') from None


def configure_memlock(service):
    # This is a ceiling for the serving user's services, not a workload launch.
    # Persist it per account so the system manager applies it after every reboot.
    unit = f'user@{service.pw_uid}.service'
    with directory(SYSTEM_UNITS / f'{unit}.d') as fd:
        # Sort after the older 90-ai-box-npu.conf manager ceiling. The speech
        # workload still applies its own smaller per-service limit.
        write_at(fd, '99-ai-box-memlock.conf', '[Service]\nLimitMEMLOCK=infinity\n', mode=0o644)
    run(['systemctl', 'daemon-reload'])


def refresh_memlock(service):
    # daemon-reload leaves an existing manager's process limits unchanged.
    # Raise them in place, avoiding a restart of the gateway and other user units.
    unit = f'user@{service.pw_uid}.service'
    value = run(['systemctl', 'show', '--property=MainPID', '--value', unit]).stdout.strip()
    if not value.isdecimal() or int(value) <= 1:
        raise ValueError('Serving user manager has no valid main PID')
    pid = int(value)
    if Path(f'/proc/{pid}').stat().st_uid != service.pw_uid:
        raise ValueError('Serving user manager PID has an unexpected owner')
    resource.prlimit(pid, resource.RLIMIT_MEMLOCK,
                    (resource.RLIM_INFINITY, resource.RLIM_INFINITY))


def provision(service, check=False, repair=False):
    expected = identity(service)
    try:
        completed = json.loads(regular_read(STATE / 'provisioned.json')) == expected
    except (FileNotFoundError, json.JSONDecodeError):
        completed = False
    if check:
        if not completed:
            raise ValueError('This image/account configuration has not completed provisioning')
        check_access(service)
        return
    if completed and not repair:
        print('Account provisioning already completed for this image helper and serving account.')
        return
    if run(['getenforce']).stdout.strip() != 'Enforcing':
        raise ValueError('Enforcing SELinux is required')
    changed = gpu_membership(service)
    subordinate_ids(service)
    run(['loginctl', 'enable-linger', service.pw_name])
    configure_memlock(service)
    # A manager started before membership changes must reacquire its groups.
    action = 'restart' if changed else 'start'
    run(['systemctl', action, f'user@{service.pw_uid}.service'])
    refresh_memlock(service)
    check_access(service)
    with directory(STATE) as fd:
        write_at(fd, 'provisioned.json', json.dumps(expected, indent=2) + '\n')
    print('GPU access, rootless Podman, linger and the memory-lock ceiling are ready.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operator', help='Accepted for compatibility with older provisioning commands')
    parser.add_argument('--serving')
    parser.add_argument('--configure-only', action='store_true', help='Record the serving account for next boot')
    parser.add_argument('--check', action='store_true', help='Check completed commissioning and host access')
    parser.add_argument('--repair', action='store_true', help='Repeat host commissioning')
    parser.add_argument('--model-storage', action='store_true',
                        help='Prepare /var/models only, for the configured serving account')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run this administrator commissioning command with sudo')
    if (args.operator or args.configure_only) and not args.serving:
        parser.error('--serving is required with --operator or --configure-only')
    if args.check and (args.serving or args.configure_only or args.repair):
        parser.error('--check cannot change the account configuration')
    if args.model_storage and (args.serving or args.configure_only or args.check or args.repair):
        parser.error('Use --model-storage alone after configuring the serving account')
    descriptor = os.open(LOCK, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.model_storage:
            prepare_model_storage(configured_account())
            print(f'Private model storage ready at {MODEL_DIR}')
            return 0
        if args.serving:
            serving_account(args.serving)
            with directory(CONFIG) as fd:
                write_at(fd, 'serving-account', args.serving + '\n', mode=0o644)
        if args.configure_only:
            print('Serving account recorded for provisioning at boot.')
            return 0
        provision(configured_account(), check=args.check, repair=args.repair)
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        # General subprocess stdout/stderr may contain private host data.
        print(f'ai-box-provision: {error}', file=sys.stderr)
        return 1
    finally:
        os.close(descriptor)


if __name__ == '__main__':
    sys.exit(main())
