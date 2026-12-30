"""Card-local Git checkout, versioned patches and conservative publication."""
import hashlib
import os
import json
from pathlib import Path
import shutil
import subprocess


def git(root, *args, data=None):
    p = subprocess.run(["git", "-c", "core.hooksPath=NUL", "-c", "core.autocrlf=false",
                        *args], cwd=root, input=data, capture_output=True, timeout=900)
    if p.returncode:
        raise ValueError("Git 操作失败：" + p.stderr.decode("utf8", "replace")[-600:])
    return p.stdout


def oid(root, *args):
    return git(root, *args).decode().strip()


def prepare(source, target, frozen=None):
    source, target = source.resolve(), target.resolve()
    if target == source or target.is_symlink():
        raise ValueError("工作区目标无效")
    if target.exists():
        raise ValueError("独立目录未完成初始化，请核对并移走该目录后重试")
    if Path(oid(source, "rev-parse", "--show-toplevel")).resolve() != source:
        raise ValueError("独立模式需要将项目目录设为 Git 仓库根目录")
    if git(source, "ls-files", "-u"):
        raise ValueError("主工程存在未解决的合并冲突")
    head = oid(source, "rev-parse", "HEAD")
    git(source, "clone", "--quiet", "--no-checkout", "--local", str(source), str(target))
    git(target, "remote", "remove", "origin")
    if frozen and head != frozen:
        raise ValueError("冻结的基线版本已变更")
    git(target, "checkout", "--quiet", "--detach", head)
    if frozen:
        (target / ".git/stagora-base").write_text(head,encoding="ascii")
        return
    # Include pre-existing tracked edits and untracked files in the private
    # baseline. Avoid copying ignored build caches and local dependencies.
    files = (git(source, "diff", "--no-renames", "--name-only", "-z", head) +
             git(source, "ls-files", "-z", "--others", "--exclude-standard"))
    for raw in set(files.split(b"\0")) - {b""}:
        name = raw.decode("utf8")
        src, dst = source / name, target / name
        if ".runs" in src.parts:
            continue
        if src.is_symlink() or dst.is_symlink() or source not in src.resolve().parents or target not in dst.resolve().parents:
            raise ValueError("独立模式不支持外部链接：" + name)
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif not src.exists() and dst.is_file():
            dst.unlink()
    if head != oid(source, "rev-parse", "HEAD"):
        raise ValueError("创建工作区时主工程已切换版本")
    git(target, "add", "-A")
    git(target, "-c", "user.name=Stagora", "-c", "user.email=local@stagora.invalid",
        "commit", "--allow-empty", "--quiet", "-m", "Local card baseline")
    (target / ".git/stagora-base").write_text(oid(target, "rev-parse", "HEAD"), encoding="ascii")


def tree(target):
    base = (target / ".git/stagora-base").read_text(encoding="ascii")
    if base != oid(target, "rev-parse", "HEAD"):
        raise ValueError("工作区 HEAD 已改变，请人工核对")
    git(target, "add", "-A")
    return base, oid(target, "write-tree")


def record(target, archive, nid):
    base, end = tree(target)
    git(target, "update-ref", "refs/stagora/" + nid.split(":")[-1], end)
    patch = git(target, "diff", "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
                "--no-renames", base, end)
    (archive / "changes.patch").write_bytes(patch)
    names = [x.decode("utf8") for x in git(target, "diff", "--name-only", "--no-renames",
                                          "-z", base, end).split(b"\0") if x]
    meta = {"base": base, "tree": end, "digest": hashlib.sha256(patch).hexdigest(), "files": names}
    (archive / "version.json").write_text(json.dumps(meta), encoding="utf8")
    return meta


def version(archive):
    return json.loads((archive / "version.json").read_text(encoding="utf8"))


def verify(target, archive):
    meta = version(archive)
    if tree(target) != (meta["base"], meta["tree"]):
        raise ValueError("独立工作区已偏离实施快照，需退回实施并重新验证")


def publish(source, target, archive, reverse=False, check_only=False, snapshot=False):
    meta = version(archive)
    patch = (archive / "changes.patch").read_bytes()
    if hashlib.sha256(patch).hexdigest() != meta["digest"]:
        raise ValueError("补丁已改变，拒绝操作")
    if not reverse and not snapshot:
        verify(target, archive)
    if not patch:
        return
    expected = meta["tree"] if reverse else meta["base"]
    # One ls-tree and hash-object per bounded batch instead of two processes per file.
    for names in batches(meta["files"]):
        entries = git(target,"ls-tree","-z",expected,"--",*(":(literal)"+n for n in names))
        prior = {}
        for line in entries.split(b"\0"):
            if line:
                header,_,raw=line.partition(b"\t")
                prior[raw.decode("utf8")]=header.split()[-1].decode()
        present=[]
        for name in names:
            path=source/name
            if path.is_symlink() or source not in path.resolve().parents or (path.exists() and not path.is_file()):
                raise ValueError("文件越界或类型已改变："+name)
            if path.is_file():
                present.append(name)
        data="".join(json.dumps(n,ensure_ascii=False)+"\n" for n in present).encode("utf8")
        hashes=git(source,"hash-object","--stdin-paths",data=data).decode().splitlines() if present else []
        actual=dict(zip(present,hashes,strict=True))
        for name in names:
            if actual.get(name)!=prior.get(name):
                raise ValueError("主工程文件已改变，已停止以保留当前修改：" + name)
    args = ["apply", "--binary", "--whitespace=nowarn"]
    if reverse:
        args.append("--reverse")
    git(source, *args, "--check", "-", data=patch)
    if not check_only:
        git(source, *args, "-", data=patch)


def batches(files):
    batch=[]
    length=0
    for name in files:
        if length+len(name.encode("utf8"))+16>24000 and batch:
            yield batch
            batch=[]
            length=0
        length+=len(name.encode("utf8"))+16
        batch.append(name)
    if batch:
        yield batch


def check_base(root, archive):
    # Read-only verification so concurrent clones never compete for index.lock.
    meta = version(archive)
    if (oid(root,"rev-parse","HEAD")!=meta["base"] or
            git(root,"diff","--name-only",meta["tree"]) or git(root,"ls-files","--others","--exclude-standard")):
        raise ValueError("冻结的工程基线已改变")


def fingerprint(root):
    # Do not remove ignored build products or user files.
    if git(root,"ls-files","--others","--ignored","--exclude-standard"):
        raise ValueError("目录含忽略文件")
    meta=root/".git"
    if meta.is_symlink() or not meta.is_dir() or meta.resolve().parent!=root:
        raise ValueError("工作区无效")
    stamp=hashlib.sha256()
    for file in sorted(meta.rglob("*")):
        if file.is_symlink() or getattr(file,"is_junction",lambda:False)():
            raise ValueError("包含链接")
        if file.is_file() and file.name!="index":
            stat=file.stat()
            # Git refreshes object mtimes when a sibling writes identical content.
            # The object name already carries its content address.
            modified=0 if meta/"objects" in file.parents else stat.st_mtime_ns
            stamp.update(f"{file.relative_to(root)} {stat.st_size} {modified}".encode())
    return stamp.hexdigest()


def seal(root,archive):
    try:
        value=fingerprint(root)
    except (OSError,ValueError):
        value=""
    (archive/"owner.json").write_text(json.dumps([str(root),value]),encoding="utf8")


def unlink_readonly(func, name, exc_info):
    """Unlink only this checkout's read-only Git object, preserving sibling attributes."""
    if os.name != "nt" or func is not os.unlink or not isinstance(exc_info[1],PermissionError):
        raise exc_info[1]
    import ctypes
    from ctypes import wintypes
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.CreateFileW.restype=wintypes.HANDLE
    handle=wintypes.HANDLE(k.CreateFileW(str(name),0x10000,7,None,3,0,None))
    if handle.value==wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # FileDispositionInfoEx: DELETE | POSIX_SEMANTICS | IGNORE_READONLY_ATTRIBUTE
        flags=wintypes.DWORD(0x13)
        if not k.SetFileInformationByHandle(handle,21,ctypes.byref(flags),ctypes.sizeof(flags)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k.CloseHandle(handle)



def capacity(source,copies,size=None):
    """Estimate tracked checkout space. Fail before starting a fleet of large clones."""
    if size is None:
        sizes=git(source,"ls-tree","-r","-l","-z","HEAD")
        size=0
        for row in sizes.split(b"\0"):
            if row:
                value=row.partition(b"\t")[0].split()[-1]
                if value.isdigit():
                    size+=int(value)
        dirty=git(source,"diff","--no-renames","--name-only","-z","HEAD")+git(source,"ls-files","-z","--others","--exclude-standard")
        for raw in set(dirty.split(b"\0"))-{b""}:
            file=source/raw.decode("utf8")
            if ".runs" not in file.parts and file.is_file() and not file.is_symlink():
                size+=file.stat().st_size
    free=shutil.disk_usage(source.parent).free
    needed=size*copies+64*1024**2
    if free<needed:
        raise ValueError(f"空间不足，{copies} 份工作副本预计至少需要 {needed/1024**3:.2f} GB，剩余 {free/1024**3:.2f} GB")

    return size
