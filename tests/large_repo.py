"""Reproducible offline Git/validation workload. Never opens an existing project."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import card_workspace as ws
import validation as checks


def main():
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        game = home / "game"
        game.mkdir()
        ws.git(game, "init", "-q")
        for i in range(2048):
            p = game / f"module{i % 32}" / f"file {i}.lua"
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(b"return 1\n")
        with (game / "assets.bin").open("wb") as f:
            for _ in range(64):
                f.write(b"0" * 1048576)
        (game / ".gitignore").write_text("cache/")
        ws.git(game, "add", "-A")
        ws.git(
            game,
            "-c",
            "user.name=lab",
            "-c",
            "user.email=lab@example.org",
            "commit",
            "-qm",
            "base",
        )
        (game / "cache").mkdir()
        (game / "cache/local.bin").write_bytes(b"0" * 1048576)
        (game / "loose.bin").write_bytes(b"1" * 1048576)
        start = perf_counter()
        size = ws.capacity(game, 5)
        assert size >= 65 * 1048576
        branch = home / "branch"
        ws.prepare(game, branch)
        assert (branch / "loose.bin").is_file() and not (branch / "cache").exists()
        print(
            f"2048 scripts + 64 MiB asset, estimate {size / 1048576:.2f} MiB per copy, checkout {perf_counter() - start:.2f}s"
        )
        start = perf_counter()
        before = checks.snapshot(branch, home / "reports")
        for p in (branch / "module0").glob("*.lua"):
            p.write_bytes(b"return 2\n")
        change = checks.changes(branch, home / "reports", before)
        assert len(change["files"]) == 64
        ws.record(branch, home, "local:abc")
        print(f"64 file change, snapshot and patch {perf_counter() - start:.2f}s")
        cfg = dict(timeout=10, git=False)
        rules = [
            dict(
                name=str(i),
                stage="review",
                paths=[f"module{i}/*"],
                argv=["{python}", "-c", "print(1)"],
            )
            for i in range(32)
        ]
        rules.append(
            dict(name="smoke", stage="review", argv=["{python}", "-c", "print(2)"])
        )
        start = perf_counter()
        rows = checks.run_checks(branch, "review", cfg, rules, change, home)
        assert [r["name"] for r in rows if r["status"] == "pass"] == ["0", "smoke"]
        print(f"incremental 2/33 commands, {perf_counter() - start:.2f}s")
        start = perf_counter()
        with patch.object(ws, "git", wraps=ws.git) as calls:
            ws.publish(game, branch, home)
            assert calls.call_count < 12
            print(
                f"publish {calls.call_count} Git commands, {perf_counter() - start:.2f}s"
            )
        ws.publish(game, branch, home, True)
        assert not ws.git(game, "diff", "HEAD")
        print("reverse OK")


if __name__ == "__main__":
    main()
