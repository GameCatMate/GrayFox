import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import migrate as migration
import runtime


class MigrationSecurityTests(unittest.TestCase):
    def test_untrusted_files_abort_before_launch_or_keychain_access(self):
        for name in ('prefs.js', 'user.js', 'process.log', 'MarionetteActivePort', 'nested/link'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                profile = root / 'profile'
                profile.mkdir(mode=0o700)
                outside = root / 'outside'
                outside.write_text('user_pref("mybro.legacyImported", true);')
                (profile / 'prefs.js').write_text(outside.read_text())
                link = profile / name
                link.parent.mkdir(exist_ok=True)
                link.unlink(missing_ok=True)
                link.symlink_to(outside)
                with patch.object(migration, 'read_passwords', return_value=[]) as read, \
                     patch.object(runtime.subprocess, 'Popen', side_effect=AssertionError('unexpected launch')):
                    with self.assertRaises((ValueError, PermissionError)):
                        migration.migrate({}, profile, passwords_only=True)
                    read.assert_not_called()
                self.assertEqual(outside.read_text(),'user_pref("mybro.legacyImported", true);')

    def test_new_destination_is_private_and_existing_shared_directory_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'new'
            migration.prepare_destination(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            path.chmod(0o755)
            with self.assertRaises(ValueError):
                migration.prepare_destination(path)

    def test_credentials_read_only_after_verified_browser_startup(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(migration,'read_passwords',return_value=[]) as read, \
             patch.object(migration,'Firefox',side_effect=PermissionError("unverified peer")):
            with self.assertRaises(PermissionError):
                migration.migrate({},Path(temp)/'profile',passwords=True)
            read.assert_not_called()

    def test_exclusive_bootstrap_rejects_late_dangling_link(self):
        with tempfile.TemporaryDirectory() as temp:
            path = migration.prepare_destination(Path(temp) / 'new')
            outside = Path(temp) / 'untouched'
            (path / 'user.js').symlink_to(outside)
            with self.assertRaises(FileExistsError):
                runtime.Firefox(path)
            self.assertFalse(outside.exists())

    def test_peer_must_own_the_exact_accepted_socket(self):
        from unittest.mock import Mock
        sock = Mock()
        sock.getsockname.return_value = ('127.0.0.1', 40001)
        sock.getpeername.return_value = ('127.0.0.1', 40002)
        proc = Mock(pid=os.getpid())
        proc.poll.return_value = None
        with patch.object(runtime.subprocess, 'run') as inspect:
            inspect.return_value.stdout = 'n127.0.0.1:40002->127.0.0.1:40000\n'
            with self.assertRaises(PermissionError):
                runtime.verify_peer(proc, sock)
            inspect.return_value.stdout = 'n127.0.0.1:40002->127.0.0.1:40001\n'
            runtime.verify_peer(proc, sock)
            self.assertIn(str(proc.pid), inspect.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
