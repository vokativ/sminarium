"""Workstation tests for move-signins.py: temporary homes owned by the current user, a fake /proc."""
import importlib.util
import os
import pathlib
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("move_signins", pathlib.Path(__file__).resolve().parents[1] / "move-signins.py")
move_signins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(move_signins)
UID, GID = os.getuid(), os.getgid()


class MoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.src, self.dst, self.proc, self.outside = root / "droid", root / "agent", root / "proc", root / "etc"
        for d in (self.src, self.dst, self.proc, self.outside):
            d.mkdir()
        self.src.chmod(0o700)
        (self.src / ".codex").mkdir()
        (self.src / ".codex/auth.json").write_text("secret")
        (self.src / ".claude.json").write_text('{"projects": {"' + str(self.src) + '/work": {}}}')
        (self.src / ".local/share/claude/versions").mkdir(parents=True)
        (self.src / ".local/share/claude/versions/2.1.301").write_text("binary")
        (self.src / ".local/bin").mkdir()
        (self.src / ".local/bin/claude").symlink_to(self.src / ".local/share/claude/versions/2.1.301")
        (self.src / ".local/bin/other").write_text("stays")

    def move(self, **kwargs):
        return move_signins.move(self.src, self.dst, UID, GID, proc=str(self.proc), **kwargs)

    def test_moves_without_copying(self):
        inode = os.stat(self.src / ".codex/auth.json").st_ino
        report = self.move()
        self.assertFalse((self.src / ".codex").exists())
        self.assertEqual(os.stat(self.dst / ".codex/auth.json").st_ino, inode)  # renamed, not copied
        self.assertEqual(sorted(report["moved"]), [".claude.json", ".codex", ".local/bin/claude", ".local/share/claude"])
        self.assertTrue((self.src / ".local/bin/other").exists())

    def test_absolute_symlink_follows_the_move(self):
        report = self.move()
        link = self.dst / ".local/bin/claude"
        self.assertEqual(os.readlink(link), str(self.dst / ".local/share/claude/versions/2.1.301"))
        self.assertEqual(link.read_text(), "binary")
        self.assertEqual(report["symlinks_repointed"], [f"{link} -> {self.dst}/.local/share/claude/versions/2.1.301"])

    def test_failed_link_rewrite_keeps_the_old_link(self):
        """PR #10 review round 3: re-pointing a link never leaves it missing; the next run re-points it."""
        with mock.patch.object(move_signins.os, "replace", mock.Mock(side_effect=OSError(28, "No space left"))):
            with self.assertRaises(move_signins.Stopped):
                self.move()
        self.assertEqual(os.readlink(self.src / ".local/bin/claude"), str(self.src / ".local/share/claude/versions/2.1.301"))
        self.move()
        self.assertEqual((self.dst / ".local/bin/claude").read_text(), "binary")
        leftovers = [p.name for d in (self.src, self.dst) if (d / ".local/bin").exists() for p in (d / ".local/bin").iterdir()
                     if ".move-signins-" in p.name]
        self.assertEqual(leftovers, [])  # the failed run removed its own temporary link

    def test_files_naming_the_old_home_are_listed_not_edited(self):
        report = self.move()
        self.assertEqual(report["files_mentioning_old_home"], {"count": 1, "first": [str(self.dst / ".claude.json")]})
        self.assertIn(str(self.src), (self.dst / ".claude.json").read_text())

    def test_existing_target_refuses_everything(self):
        (self.dst / ".claude.json").write_text("{}")
        with self.assertRaises(move_signins.Refused):
            self.move()
        self.assertTrue((self.src / ".codex/auth.json").exists())

    def test_source_home_open_to_others_refuses(self):
        self.src.chmod(0o755)
        with self.assertRaisesRegex(move_signins.Refused, "0700"):
            self.move()

    def test_symlink_planted_in_the_new_home_is_not_followed(self):
        """PR #10 review P0: the new user owns the target home; a symlinked parent must not send anything elsewhere."""
        (self.dst / ".local").symlink_to(self.outside)
        with self.assertRaises(move_signins.Stopped):
            self.move()
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertTrue((self.src / ".local/bin/claude").is_symlink())  # still in the old home, to be moved later

    def test_name_taken_after_the_check_is_not_replaced(self):
        (self.dst / "taken").write_text("theirs")
        (self.src / "mine").write_text("mine")
        fd = os.open(self.dst, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaises(FileExistsError):
                move_signins.rename_noreplace(self.src / "mine", fd, "taken")
        finally:
            os.close(fd)
        self.assertEqual((self.dst / "taken").read_text(), "theirs")

    def test_interrupted_run_finishes_on_the_next(self):
        """PR #10 review P2: a run that stops part-way leaves usable items, and the next run moves the rest."""
        real, calls = move_signins.rename_noreplace, []
        def flaky(src, fd, name):
            calls.append(name)
            if len(calls) == 2:
                raise OSError(5, "I/O error")
            real(src, fd, name)
        with mock.patch.object(move_signins, "rename_noreplace", flaky):
            with self.assertRaisesRegex(move_signins.Stopped, "run again"):
                self.move()
        report = self.move()
        self.assertEqual(len(report["moved"]), 3)
        for item in (".codex", ".claude.json", ".local/bin/claude", ".local/share/claude"):
            self.assertFalse(os.path.lexists(self.src / item), item)
            self.assertTrue(os.path.lexists(self.dst / item), item)
        self.assertEqual((self.dst / ".local/bin/claude").read_text(), "binary")

    def test_unlistable_directory_stops_the_item_before_its_rename(self):
        """PR #10 review round 2: os.walk must not skip a directory it cannot list and move the item half-finished."""
        locked = self.src / ".codex/sessions"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        if os.access(locked, os.R_OK):
            self.skipTest("running as root: permissions do not stop listing")
        with self.assertRaisesRegex(move_signins.Refused, "cannot read all of .codex"):
            self.move()
        self.assertTrue((self.src / ".codex/auth.json").exists())
        self.assertFalse(os.path.lexists(self.dst / ".codex"))
        # A directory that becomes unlistable after the check stops the item at its chown, before its rename.
        with mock.patch.object(move_signins, "plan", lambda s, t, items, uid, gid: [".codex"]):
            with self.assertRaisesRegex(move_signins.Stopped, "stopped at .codex"):
                self.move()
        self.assertFalse(os.path.lexists(self.dst / ".codex"))

    def test_fifo_does_not_hang_the_scan(self):
        """PR #10 review round 4: opening a FIFO with no writer would block for ever."""
        os.mkfifo(self.src / ".codex/pipe")
        self.assertIn(".codex", self.move(dry_run=True)["moved"])

    def test_file_hard_linked_from_outside_refuses(self):
        """PR #10 review round 4: chowning it would give the new user the file at its other path too."""
        os.link(self.src / ".codex/auth.json", self.src / "elsewhere")
        with self.assertRaisesRegex(move_signins.Refused, "hard-linked"):  # refused before any chown, so any uid works
            move_signins.move(self.src, self.dst, UID + 1, GID + 1, proc=str(self.proc))
        os.unlink(self.src / "elsewhere")
        os.link(self.src / ".codex/auth.json", self.src / ".codex/auth-copy.json")  # both names are moved: fine
        self.move()
        self.assertEqual(os.stat(self.dst / ".codex/auth-copy.json").st_ino, os.stat(self.dst / ".codex/auth.json").st_ino)

    def interrupt_at(self, item):
        """Run once, failing when the given item is being prepared (after the items before it were moved)."""
        real = move_signins.chown_tree
        def chown_tree(path, uid, gid):
            if path == self.src / item:
                raise OSError(5, "I/O error")
            real(path, uid, gid)
        with mock.patch.object(move_signins, "chown_tree", chown_tree):
            with self.assertRaisesRegex(move_signins.Stopped, f"stopped at {item}"):
                self.move()

    def test_rerun_repoints_links_into_items_already_moved(self):
        """PR #10 review round 5: the rerun still knows the items the first run moved."""
        (self.src / ".claude").mkdir()
        (self.src / ".claude/state").symlink_to(self.src / ".codex/auth.json")
        real = move_signins.repoint
        with mock.patch.object(move_signins, "repoint", lambda path, *a: [] if path == self.src / ".claude" else real(path, *a)):
            self.interrupt_at(".claude")
        self.assertFalse((self.src / ".codex").exists())  # moved by the first run
        self.move()
        self.assertEqual(os.readlink(self.dst / ".claude/state"), str(self.dst / ".codex/auth.json"))
        self.assertEqual((self.dst / ".claude/state").read_text(), "secret")

    def test_rerun_accepts_a_hard_link_into_an_item_already_moved(self):
        """PR #10 review round 5: a hard link between two items, one moved before the interruption, is not external."""
        (self.src / ".claude").mkdir()
        os.link(self.src / ".codex/auth.json", self.src / ".claude/shared")
        self.interrupt_at(".claude")
        self.move()
        self.assertEqual(os.stat(self.dst / ".claude/shared").st_ino, os.stat(self.dst / ".codex/auth.json").st_ino)

    def test_existing_file_with_a_temporary_like_name_survives(self):
        """PR #10 review round 5: a file that happens to have the temporary link's old fixed name is never removed."""
        (self.src / ".codex/link").symlink_to(self.src / ".claude.json")
        (self.src / ".codex/link.move-signins-tmp").write_text("not ours")
        self.move()
        self.assertEqual((self.dst / ".codex/link.move-signins-tmp").read_text(), "not ours")
        self.assertEqual(os.readlink(self.dst / ".codex/link"), str(self.dst / ".claude.json"))
        self.assertEqual(sorted(p.name for p in (self.dst / ".codex").iterdir()),
                         ["auth.json", "link", "link.move-signins-tmp"])

    def test_busy_item_refuses_everything(self):
        (self.proc / "4242").mkdir()
        (self.proc / "4242/exe").symlink_to(self.src / ".local/share/claude/versions/2.1.301")
        with self.assertRaisesRegex(move_signins.Refused, "4242"):
            self.move()
        self.assertTrue((self.src / ".codex/auth.json").exists())

    def test_open_or_mapped_file_counts_as_busy(self):
        (self.proc / "7/fd").mkdir(parents=True)
        (self.proc / "7/fd/3").symlink_to(self.src / ".codex/auth.json")
        (self.proc / "8").mkdir()
        (self.proc / "8/maps").write_text("00400000-00452000 r-xp 00000000 08:02 173521\n"
                                          f"00651000-00652000 r--p 00051000 08:02 173521 {self.src}/.local/share/claude/lib.so\n")
        self.assertEqual(sorted(move_signins.busy([str(self.src / ".codex"), str(self.src / ".local/share/claude")],
                                                  str(self.proc))), [7, 8])

    def test_prefix_is_not_inside(self):
        self.assertFalse(move_signins.inside("/home/droid/.codexx", ["/home/droid/.codex"]))
        self.assertTrue(move_signins.inside("/home/droid/.codex/auth.json", ["/home/droid/.codex"]))

    def test_dry_run_and_second_run_change_nothing(self):
        self.assertIn(".codex", self.move(dry_run=True)["moved"])
        self.assertTrue((self.src / ".codex").exists())
        self.move()
        self.assertEqual(self.move()["moved"], [])


if __name__ == "__main__":
    unittest.main()
