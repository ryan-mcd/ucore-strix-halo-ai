"""Check the installed network helper and actual Quadlet generation without starting containers."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

assert shutil.which('pasta'), 'The passt package must provide pasta'
help_result = subprocess.run(['pasta', '--help'], capture_output=True, text=True)
help_text = help_result.stdout + help_result.stderr
for option in ('--no-map-gw', '--map-guest-addr'):
    assert option in help_text, f'Installed pasta lacks required option: {option}'

with tempfile.TemporaryDirectory(prefix='ai-box-network-') as temporary:
    Path(temporary, 'network-fixture.container').write_text(
        '[Container]\n'
        'Image=localhost/ai-box-network-fixture\n'
        'Pull=never\n'
        'Network=pasta:--no-map-gw,--map-guest-addr,none\n'
        'PublishPort=127.0.0.1:8080:8080\n'
    )
    result = subprocess.run(['/usr/lib/systemd/system-generators/podman-system-generator',
                             '--user', '--dryrun'],
                            env=dict(os.environ, QUADLET_UNIT_DIRS=temporary),
                            capture_output=True, text=True, check=True)
    starts = [line.split('=', 1)[1] for line in result.stdout.splitlines() if line.startswith('ExecStart=')]
    assert len(starts) == 1, 'Quadlet did not generate exactly one service start command'
    arguments = shlex.split(starts[0])
    assert arguments[arguments.index('--network') + 1] == 'pasta:--no-map-gw,--map-guest-addr,none', starts[0]
    assert '--publish' in arguments and '127.0.0.1:8080:8080' in arguments, starts[0]
    assert not any('slirp4netns' in argument for argument in arguments)
print('Network: installed pasta options and rootless Quadlet generation passed; live forwarding is separate acceptance.')
