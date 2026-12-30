from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup
import managed_process as jobs
import card_workspace as ws


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()

    def test_cancel_tree(self):
        log = self.path / "started"
        late = self.path / "late"
        script = ("import time,pathlib; pathlib.Path('started').touch(); time.sleep(1);"
                  "pathlib.Path('late').touch()")
        parent = f"import subprocess,sys; subprocess.call([sys.executable,'-c',{script!r}])"
        result = []
        def execute():
            try:
                jobs.run("task", "cancel", [sys.executable, "-c", parent], 15, cwd=self.path)
            except ValueError:
                result.append("cancelled")
        t = threading.Thread(target=execute)
        t.start()
        for _ in range(100):
            if log.exists():
                break
            time.sleep(.03)
        self.assertTrue(log.exists())
        self.assertTrue(jobs.status("task")["pid"])
        jobs.stop("task")
        t.join(3)
        self.assertFalse(t.is_alive())
        time.sleep(1.1)
        self.assertEqual(result, ["cancelled"])
        self.assertFalse(late.exists())
        jobs.finish("task")

    def test_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            jobs.run("timeout", "test", [sys.executable, "-c", "import time;time.sleep(10)"], .25)
        self.assertIsNone(jobs.status("timeout")["pid"])
        jobs.finish("timeout")

    def test_versions_and_binary(self):
        src = self.path/"repo"
        dst = self.path/"clone"
        src.mkdir()
        ws.git(src, "init", "-q")
        (src/"old").write_bytes(b"old")
        ws.git(src, "add", "old")
        ws.git(src, "-c", "user.name=test", "-c", "user.email=a@example.org", "commit", "-qm", "init")
        (src/"old").write_bytes(b"local")
        ws.prepare(src, dst)
        (dst/"old").unlink()
        (dst/"new.bin").write_bytes(b"\0\1\2")
        record = ws.record(dst, self.path, "local:test")
        self.assertEqual(set(record["files"]), {"old","new.bin"})
        ws.publish(src,dst,self.path)
        self.assertFalse((src/"old").exists())
        self.assertEqual((src/"new.bin").read_bytes(),b"\0\1\2")
        ws.publish(src,dst,self.path,True)
        self.assertEqual((src/"old").read_bytes(), b"local")
        self.assertFalse((src/"new.bin").exists())
        (dst/"extra").touch()
        with self.assertRaises(ValueError):
            ws.publish(src,dst,self.path)

    def test_backup(self):
        data = self.path/"data"
        boards = self.path/"boards"
        archive = self.path/"game"/"card"/".runs"/"attempt"
        dest = self.path/"backup"
        restored = self.path/"restored"
        data.mkdir()
        boards.mkdir()
        archive.mkdir(parents=True)
        (boards/"attachment").write_bytes(b"hermes")
        (archive/"changes.patch").write_bytes(b"patch")
        con = sqlite3.connect(data/"workbench.db")
        self.addCleanup(con.close)
        con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE flow_cards(stage_status,board_slug,root_task_id);
            CREATE TABLE issue_meta(board_slug,task_id,issue_key);
            CREATE TABLE project_meta(board_slug,workdir);
            CREATE TABLE flow_attempts(archive);
        """)
        con.execute("INSERT INTO flow_attempts VALUES(?)", (str(archive),))
        con.commit()
        n = backup.snapshot(data,boards,dest)
        self.assertEqual(n,3)
        self.assertEqual(backup.restore(dest,restored,True),3)
        copy = sqlite3.connect(restored/"data/workbench.db")
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("select * from flow_attempts").fetchone()[0],str(archive))
        self.assertEqual((restored/"projects/0/.runs/attempt/changes.patch").read_bytes(),b"patch")
        (restored/"hermes-boards/attachment").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            backup.restore(dest,restored,True)
        (dest/"hermes-boards/attachment").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            backup.restore(dest)


if __name__ == "__main__":
    unittest.main()
