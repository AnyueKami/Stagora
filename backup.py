"""Consistent local Stagora snapshots. Restore never overwrites existing changes."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

ROOT = Path(__file__).resolve().parent
HERMES = Path(os.getenv("HERMES_HOME") or Path(os.environ.get("LOCALAPPDATA", "")) / "hermes")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_file(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        with src.open("rb") as f:
            sqlite = f.read(16) == b"SQLite format 3\0"
        if sqlite:
            old = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
            new = sqlite3.connect(dst)
            try:
                old.backup(new)
                if new.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("数据库完整性检查失败：" + str(src))
            finally:
                new.close()
                old.close()
            return
    shutil.copy2(src, dst)


def snapshot(data, boards, dest):
    dest.mkdir(parents=True, exist_ok=False)
    roots, hashes = {}, {}

    def add(name, folder):
        folder = folder.resolve()
        if folder in dest.resolve().parents or folder == dest.resolve():
            raise ValueError("备份目标不能嵌套在数据源内")
        if not folder.is_dir():
            raise FileNotFoundError(str(folder))
        if str(folder) in roots.values():
            return
        roots[name] = str(folder)
        for src in folder.rglob("*"):
            if src.is_symlink() or (hasattr(src, "is_junction") and src.is_junction()):
                raise ValueError("请单独处理链接：" + str(src))
            if src.is_dir():
                continue
            if src.name.endswith(("-wal", "-shm", "-journal")) or src in (data / "server.pid",data / "workbench.db.lock"):
                continue
            key = name + "/" + src.relative_to(folder).as_posix()
            dst = dest / key
            copy_file(src, dst)
            hashes[key] = digest(dst)

    add("data", data)
    db = dest / "data/workbench.db"
    if db.exists():
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            if conn.execute("SELECT 1 FROM flow_cards WHERE stage_status IN ('running','queued') LIMIT 1").fetchone():
                raise ValueError("请先等待运行和排队任务完成，或取消后再备份")
            if "graph" in {row[1] for row in conn.execute("PRAGMA table_info(flow_cards)")}:
                for row in conn.execute("SELECT graph FROM flow_cards WHERE graph!=''"):
                    if any(n["state"]=="running" for n in json.loads(row[0])["nodes"].values()):
                        raise ValueError("还有活动协作分支")
            folders = set()
            for row in conn.execute("SELECT * FROM flow_attempts"):
                if "archive" in row.keys() and row["archive"]:
                    folder = Path(row["archive"])
                    if not folder.is_dir():
                        if "stage" in row.keys() and row["stage"].startswith("node:") and row["decision"]!="pass":
                            continue
                        raise FileNotFoundError(str(folder))
                    if folder.is_dir():
                        folders.add(folder.parent.parent)
            for row in conn.execute(
                "SELECT f.*,i.issue_key,p.workdir FROM flow_cards f JOIN issue_meta i "
                "ON f.root_task_id=i.task_id AND f.board_slug=i.board_slug "
                "LEFT JOIN project_meta p ON p.board_slug=f.board_slug"):
                if "graph" in row.keys() and row["graph"]:
                    for n in json.loads(row["graph"])["nodes"].values():
                        if n.get("path") and Path(n["path"]).is_dir():
                            folders.add(Path(n["path"]))
                if "checkout" in row.keys() and row["checkout"]:
                    folders.add(Path(row["checkout"]))
                if row["workdir"] and row["issue_key"]:
                    from server import safe_dirname
                    folder = Path(row["workdir"]) / safe_dirname(row["module"]) / safe_dirname(row["issue_key"])
                    if folder.is_dir():
                        folders.add(folder)
            for index, folder in enumerate(sorted(folders)):
                if not folder.resolve().is_relative_to(data.resolve()):
                    add(f"projects/{index}", folder)
        finally:
            conn.close()
    if boards.exists():
        add("hermes-boards", boards)
    elif db.exists():
        raise FileNotFoundError("未找到 Hermes 看板目录：" + str(boards))
    manifest = {"roots": roots, "files": hashes}
    (dest / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    return len(hashes)


def restore(src, output=None, apply=False):
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf8"))
    pending = []
    for key, expected in manifest["files"].items():
        base = next(n for n in manifest["roots"] if key.startswith(n + "/"))
        root = (output / base if output else Path(manifest["roots"][base])).resolve()
        file = (src / key).resolve()
        dest = (root / key[len(base)+1:]).resolve()
        if (src.resolve() not in file.parents or root not in dest.parents or
                (output and output.resolve() not in dest.parents)):
            raise ValueError("备份路径无效")
        if digest(file) != expected:
            raise ValueError("备份校验失败：" + key)
        if not apply:
            continue
        if dest.exists():
            if digest(dest) != expected:
                raise ValueError("保留现有文件，请先移走冲突文件或恢复到新目录：" + str(dest))
            continue
        if Path(str(dest)+"-wal").exists() or Path(str(dest)+"-shm").exists():
            raise ValueError("存在数据库临时文件：" + str(dest))
        pending.append((file, dest))
    for file, dest in pending:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with file.open("rb") as reader, dest.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        shutil.copystat(file, dest)
    return len(manifest["files"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--restore", type=Path)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.restore or opts.verify:
        count = restore(opts.restore or opts.verify, opts.output, bool(opts.restore))
        print("恢复完成" if opts.restore else "校验通过", count)
    else:
        dest = ROOT / "backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        count = snapshot(ROOT / "data", HERMES / "kanban" / "boards", dest)
        print("备份完成", count, dest)
