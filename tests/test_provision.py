"""Privileged commissioning boundaries tested with temporary files and mocked host tools."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('provision', ROOT / 'system_files/usr/share/ai-box/provision.py')
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


class ProvisionBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.serving = SimpleNamespace(pw_name='serving_83', pw_uid=10083, pw_gid=10083,
                                       pw_dir='/home/serving_83')

    def test_rejects_root_execution_by_an_unprivileged_caller_before_writes(self):
        with patch.object(provision.os, 'geteuid', return_value=1000), \
             patch.object(provision.sys, 'argv', ['ai-box-provision']), \
             patch.object(provision, 'serving_account') as account, \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                provision.main()
            account.assert_not_called()

    def test_account_names_cannot_be_shell_fragments(self):
        for name in ('someone;id', '--flag'):
            with self.subTest(name=name), patch.object(provision.pwd, 'getpwnam') as lookup:
                with self.assertRaises(ValueError):
                    provision.serving_account(name)
                lookup.assert_not_called()

    def test_model_store_is_private_persistent_and_does_not_adopt_existing_paths(self):
        self.assertEqual(provision.MODEL_DIR, Path('/var/models'))
        store = self.root / 'models'
        owner = SimpleNamespace(pw_uid=os.geteuid(), pw_gid=os.getegid(), pw_name='fixture')
        with patch.object(provision, 'MODEL_DIR', store):
            provision.prepare_model_storage(owner)
            self.assertEqual(store.stat().st_mode & 0o777, 0o700)
            (store / 'weight').write_text('existing')
            with patch.object(os, 'fchown') as chown:
                provision.prepare_model_storage(owner)
                with self.assertRaisesRegex(ValueError, 'left unchanged'):
                    other = SimpleNamespace(pw_uid=owner.pw_uid + 1, pw_name='other')
                    provision.prepare_model_storage(other)
                store.chmod(0o755)
                with self.assertRaises(ValueError):
                    provision.prepare_model_storage(owner)
                store.rename(self.root / 'other')
                store.symlink_to(self.root / 'other', target_is_directory=True)
                with self.assertRaises(ValueError):
                    provision.prepare_model_storage(owner)
                chown.assert_not_called()
            self.assertEqual((store / 'weight').read_text(), 'existing')
            self.assertEqual(store.stat().st_mode & 0o777, 0o755)

    def test_explicit_storage_setup_only_uses_configured_account(self):
        with patch.object(provision, 'LOCK', self.root / 'lock'), \
             patch.object(os, 'geteuid', return_value=0), \
             patch.object(provision.sys, 'argv', ['ai-box-provision', '--model-storage']), \
             patch.object(provision, 'configured_account', return_value=self.serving), \
             patch.object(provision, 'prepare_model_storage') as prepare, \
             patch.object(provision, 'provision') as commission:
            self.assertEqual(provision.main(), 0)
            prepare.assert_called_once_with(self.serving)
            commission.assert_not_called()

    def test_root_and_privileged_serving_accounts_are_rejected(self):
        for privileged in ('wheel', 'sudo', 'docker'):
            with self.subTest(group=privileged), \
                 patch.object(provision.pwd, 'getpwnam', return_value=self.serving), \
                 patch.object(provision.os, 'getgrouplist', return_value=[10083, 900]), \
                 patch.object(provision.grp, 'getgrgid', side_effect=lambda gid: SimpleNamespace(
                     gr_name=privileged if gid == 900 else 'serving_83')):
                with self.assertRaisesRegex(ValueError, 'administrator'):
                    provision.serving_account(self.serving.pw_name)
        with patch.object(provision.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=0)):
            with self.assertRaisesRegex(ValueError, 'unprivileged'):
                provision.serving_account('root')

    def test_subordinate_ranges_are_allocated_after_other_accounts(self):
        for name in ('subuid', 'subgid'):
            (self.root / name).write_text('somebody:100000:65536\n')
        with patch.object(provision, 'SUBIDS', self.root), patch.object(provision, 'run') as run:
            provision.subordinate_ids(self.serving)
        self.assertEqual(run.call_args_list[0].args[0],
                         ['usermod', '--add-subuids', '165536-231071', 'serving_83'])
        self.assertEqual(run.call_args_list[1].args[0],
                         ['usermod', '--add-subgids', '165536-231071', 'serving_83'])

    def test_existing_overlapping_or_small_subordinate_ranges_fail_before_mutation(self):
        for contents in ('serving_83:100000:100\n',
                         'serving_83:100000:65536\nother:120000:65536\n'):
            (self.root / 'subuid').write_text(contents)
            with self.subTest(contents=contents), patch.object(provision, 'SUBIDS', self.root), \
                 patch.object(provision, 'run') as run:
                with self.assertRaises(ValueError):
                    provision.subordinate_ids(self.serving)
                run.assert_not_called()

    def test_valid_numeric_uid_subordinate_ranges_are_reused(self):
        for name in ('subuid', 'subgid'):
            (self.root / name).write_text('10083:200000:65536\nother:300000:65536\n')
        with patch.object(provision, 'SUBIDS', self.root), patch.object(provision, 'run') as run:
            provision.subordinate_ids(self.serving)
            run.assert_not_called()

    def test_atomic_write_rejects_account_controlled_destination_symlinks(self):
        outside = self.root / 'outside'
        outside.write_text('preserve')
        (self.root / 'serving-account').symlink_to(outside)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ValueError):
            provision.write_at(fd, 'serving-account', 'replacement')
        self.assertEqual(outside.read_text(), 'preserve')

    def test_failed_preflight_never_marks_provisioning_complete(self):
        with patch.object(provision, 'STATE', self.root), \
             patch.object(provision, 'regular_read', side_effect=FileNotFoundError), \
             patch.object(provision, 'run', return_value=SimpleNamespace(stdout='Enforcing')), \
             patch.object(provision, 'gpu_membership'), \
             patch.object(provision, 'subordinate_ids'), \
             patch.object(provision, 'configure_memlock'), \
             patch.object(provision, 'refresh_memlock'), \
             patch.object(provision, 'directory') as directory:
            with self.assertRaisesRegex(ValueError, 'Rootless Podman'):
                provision.provision(self.serving)
            directory.assert_not_called()
        self.assertFalse((self.root / 'provisioned.json').exists())

    def test_memlock_update_validates_the_manager_identity_without_restarting_it(self):
        with patch.object(provision, 'run', return_value=SimpleNamespace(stdout='1234\n')) as run, \
             patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=self.serving.pw_uid)), \
             patch.object(provision.resource, 'prlimit') as limit:
            provision.refresh_memlock(self.serving)
            run.assert_called_once_with(['systemctl', 'show', '--property=MainPID', '--value',
                                         'user@10083.service'])
            unlimited = provision.resource.RLIM_INFINITY
            limit.assert_called_once_with(1234, provision.resource.RLIMIT_MEMLOCK,
                                          (unlimited, unlimited))
        for value, uid in [('0', self.serving.pw_uid), ('not-a-pid', self.serving.pw_uid),
                           ('1234', 0)]:
            with patch.object(provision, 'run', return_value=SimpleNamespace(stdout=value)), \
                 patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=uid)), \
                 patch.object(provision.resource, 'prlimit') as limit:
                with self.assertRaises(ValueError):
                    provision.refresh_memlock(self.serving)
                limit.assert_not_called()

    def test_memlock_dropin_only_targets_the_configured_user_manager(self):
        with patch.object(provision, 'SYSTEM_UNITS', self.root), \
             patch.object(provision, 'directory') as directory, \
             patch.object(provision, 'write_at') as write, \
             patch.object(provision, 'run') as run:
            provision.configure_memlock(self.serving)
            directory.assert_called_once_with(self.root / 'user@10083.service.d')
            write.assert_called_once_with(directory.return_value.__enter__.return_value,
                                          '99-ai-box-memlock.conf',
                                          '[Service]\nLimitMEMLOCK=infinity\n', mode=0o644)
            run.assert_called_once_with(['systemctl', 'daemon-reload'])

    def test_podman_failure_reports_stderr_without_stdout_or_terminal_controls(self):
        failure = subprocess.CalledProcessError(125, ['podman', 'info'],
                                              output='PRIVATE OUTPUT',
                                              stderr='Error: storage permission denied\n\x1b[31m')
        with patch.object(provision, 'run', side_effect=failure):
            with self.assertRaises(ValueError) as caught:
                provision.rootless_preflight(self.serving)
        message = str(caught.exception)
        self.assertIn('serving_83 (exit 125)', message)
        self.assertIn('storage permission denied', message)
        self.assertNotIn('PRIVATE OUTPUT', message)
        self.assertNotIn('\x1b', message)

    def test_preflight_uses_serving_home_and_does_not_need_a_management_connection(self):
        with patch.object(provision, 'run', side_effect=[SimpleNamespace(stdout='true\n'),
                          SimpleNamespace(stdout='yes\n'), SimpleNamespace(stdout='')]) as run:
            provision.check_access(self.serving)
        podman, linger, doctor = run.call_args_list
        self.assertEqual(podman.kwargs['cwd'], self.serving.pw_dir)
        self.assertIn('XDG_RUNTIME_DIR=/run/user/10083', podman.args[0])
        self.assertIn('DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/10083/bus', podman.args[0])
        self.assertEqual(linger.args[0][0], 'loginctl')
        self.assertEqual(doctor.args[0], ['runuser', '-u', 'serving_83', '--', '/usr/bin/ai-box', 'doctor'])
        self.assertEqual(doctor.kwargs['cwd'], self.serving.pw_dir)

    def test_podman_failure_diagnostic_is_bounded_and_handles_missing_stderr(self):
        for stderr in (None, 'x' * 10000):
            failure = subprocess.CalledProcessError(125, ['podman', 'info'], stderr=stderr)
            with self.subTest(stderr_length=len(stderr or '')), \
                 patch.object(provision, 'run', side_effect=failure):
                with self.assertRaises(ValueError) as caught:
                    provision.rootless_preflight(self.serving)
                self.assertLess(len(str(caught.exception)), 4200)
                if stderr is None:
                    self.assertIn('no stderr was returned', str(caught.exception))

    def test_completed_state_is_specific_to_the_helper_and_serving_account(self):
        expected = provision.identity(self.serving)
        with patch.object(provision, 'regular_read', return_value=json.dumps(expected)), \
             patch.object(provision, 'run') as run:
            provision.provision(self.serving)
            run.assert_not_called()
        changed = dict(expected, serving='another_user')
        with patch.object(provision, 'regular_read', return_value=json.dumps(changed)), \
             patch.object(provision, 'run', return_value=SimpleNamespace(stdout='Permissive')):
            with self.assertRaisesRegex(ValueError, 'SELinux'):
                provision.provision(self.serving)

    def test_image_unit_needs_only_machine_configuration(self):
        text = (ROOT / 'system_files/usr/lib/systemd/system/ai-box-provision.service').read_text()
        self.assertIn('ExecStart=/usr/bin/ai-box-provision', text)
        self.assertIn('ConditionPathExists=/etc/ai-box/serving-account', text)
        self.assertNotIn('sshd.service', text)
        self.assertNotIn('/etc/ucore-autorebase/signed', text)
        self.assertNotIn('/etc/ai-box/provision.sh', text)


if __name__ == '__main__':
    unittest.main()
