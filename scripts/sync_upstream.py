#!/usr/bin/env python3
"""同步上游 AxData 仓库到本适配器工作区。

本仓库是 AxData 的派生物：上游提供 libs/axdata_core、packages/*、apps/api 等
运行时，本仓库在此之上增加了 /tick/* 适配层、面板配置与部署脚本。
两边没有共同提交历史，不能直接 `git merge`，所以按三方比较做增量同步：

1. 记录上一次同步的上游提交（baseline，见 .upstream-sync.json）；
2. 取 upstream/main 最新提交，计算 baseline -> latest 的文件变更；
3. 逐文件比较 baseline / 本地工作区 / latest 的 blob 内容：
   - 本地未改：采用上游版本；
   - 本地已改但上游未改：保留本地版本；
   - 两侧都改：报告冲突，不覆盖，留给人工合并。

比较使用 git blob 哈希（经 .gitattributes 归一），避免 Windows
core.autocrlf 造成的假冲突。写回使用 `git restore --worktree`，同样保留
行尾转换。

默认只检查（--check），显式传 --apply 才写入。

用法：
    python scripts/sync_upstream.py            # 检查，不写
    python scripts/sync_upstream.py --apply    # 应用上游更新
    python scripts/sync_upstream.py --remote https://github.com/electkismet/AxData.git
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_FILE = REPO_ROOT / ".upstream-sync.json"
DEFAULT_REMOTE = "https://github.com/electkismet/AxData.git"
UPSTREAM_REF = "upstream/main"

# 仅原仓库有意义的文件：保留本地现状，不跟随上游。
LOCAL_ONLY_PATHS = {
    ".github/workflows/pages.yml",
}


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def rev(ref: str) -> str:
    return git("rev-parse", ref).stdout.strip()


def ensure_remote(url: str) -> None:
    remotes = git("remote").stdout.split()
    if "upstream" in remotes:
        if git("remote", "get-url", "upstream").stdout.strip() != url:
            git("remote", "set-url", "upstream", url)
        return
    git("remote", "add", "upstream", url)


def fetch_upstream(offline: bool) -> bool:
    """拉取 upstream/main；离线或网络失败时返回 False，由调用方决定是否继续。"""
    if offline:
        return rev(UPSTREAM_REF) != ""
    result = git("fetch", "--no-tags", "upstream", "main", check=False)
    if result.returncode != 0:
        print(f"拉取上游失败：{result.stderr.strip()}", file=sys.stderr)
        print("可稍后重试，或用 --offline 基于本地已有的 upstream/main 检查。", file=sys.stderr)
        return False
    return True


def load_baseline() -> dict[str, str] | None:
    if not BASELINE_FILE.is_file():
        return None
    try:
        data = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("commit"):
        return None
    return data


def blob_sha(commit: str, path: str) -> str | None:
    """提交内该路径的 blob 哈希；路径不存在返回 None。"""
    result = git("rev-parse", f"{commit}:{path}", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def worktree_sha(path: str) -> str | None:
    """工作区文件按 git 规则（含 .gitattributes 过滤）计算出的 blob 哈希。"""
    target = REPO_ROOT / path
    if not target.is_file():
        return None
    result = subprocess.run(
        ["git", "hash-object", "--path", path, "--stdin"],
        cwd=REPO_ROOT,
        input=target.read_bytes(),
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"hash-object failed for {path}: {result.stderr!r}")
    return result.stdout.decode().strip()


def changed_paths(base: str, latest: str) -> list[tuple[str, str]]:
    out = git("diff", "--name-status", "--no-renames", base, latest).stdout
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            rows.append((parts[0], parts[1]))
    return rows


def restore_from(commit: str, path: str) -> None:
    git("restore", f"--source={commit}", "--worktree", "--", path)


def write_baseline(commit: str, url: str) -> None:
    payload = {
        "upstream": url,
        "ref": UPSTREAM_REF,
        "commit": commit,
        "synced_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    BASELINE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="同步上游 AxData 代码")
    parser.add_argument("--apply", action="store_true", help="写入变更（默认只检查）")
    parser.add_argument("--check", action="store_true", help="只检查（默认行为）")
    parser.add_argument("--remote", default=DEFAULT_REMOTE, help="上游仓库地址")
    parser.add_argument(
        "--offline", action="store_true", help="不拉取，使用本地已有的 upstream/main"
    )
    args = parser.parse_args()
    apply = args.apply and not args.check

    if not (REPO_ROOT / ".git").exists():
        print("当前目录不是 git 仓库", file=sys.stderr)
        return 2

    ensure_remote(args.remote)
    if not fetch_upstream(args.offline):
        return 2
    latest = rev(UPSTREAM_REF)

    baseline = load_baseline()
    if baseline is None:
        # 首次运行：当前工作区默认已包含上游 HEAD，直接记为基线。
        write_baseline(latest, args.remote)
        print(f"已建立上游基线：{latest[:12]}（{args.remote}）")
        print("后续运行将基于该提交做增量同步。")
        return 0

    base = baseline["commit"]
    if base == latest:
        print(f"上游已是最新：{latest[:12]}（无变更）")
        return 0

    rows = changed_paths(base, latest)
    if not rows:
        print(f"上游提交推进到 {latest[:12]}，但文件树无差异。")
        if apply:
            write_baseline(latest, args.remote)
        return 0

    adopted: list[str] = []
    kept_local: list[str] = []
    conflicts: list[str] = []
    skipped: list[str] = []

    for status, path in rows:
        if path in LOCAL_ONLY_PATHS:
            skipped.append(f"{status}\t{path}\t(本地保留)")
            continue

        local = worktree_sha(path)
        base_sha = None if status == "A" else blob_sha(base, path)
        new_sha = None if status == "D" else blob_sha(latest, path)

        if status == "D":
            if local is None:
                continue
            if local == base_sha:
                if apply:
                    (REPO_ROOT / path).unlink()
                adopted.append(f"D\t{path}")
            else:
                conflicts.append(f"D\t{path}\t(本地有修改，未删除)")
            continue

        if status == "A":
            if local is None:
                if apply:
                    restore_from(latest, path)
                adopted.append(f"A\t{path}")
            elif local == new_sha:
                continue
            else:
                conflicts.append(f"A\t{path}\t(本地已有同名文件)")
            continue

        # status == "M"
        if local is None:
            if apply:
                restore_from(latest, path)
            adopted.append(f"M\t{path}\t(本地缺失，已恢复)")
            continue
        if local == base_sha:
            if apply:
                restore_from(latest, path)
            adopted.append(f"M\t{path}")
            continue
        if local == new_sha:
            continue
        if base_sha == new_sha:
            kept_local.append(f"M\t{path}\t(上游未变，保留本地)")
            continue
        conflicts.append(f"M\t{path}\t(上游与本地均修改)")

    mode = "已应用" if apply else "检查结果（未写入，加 --apply 执行）"
    print(f"上游基线 {base[:12]} -> {latest[:12]}，共 {len(rows)} 个文件变更。{mode}")

    for title, items in (
        ("采用上游", adopted),
        ("保留本地", kept_local),
        ("本地保留（不同步）", skipped),
        ("冲突", conflicts),
    ):
        if not items:
            continue
        print(f"\n[{title}] {len(items)}")
        for item in items:
            print(f"  {item}")

    if conflicts:
        print("\n存在冲突，未覆盖这些文件；请人工合并后重新运行。")
        if apply and not adopted and not kept_local:
            return 1
    if apply:
        write_baseline(latest, args.remote)
        print(f"\n基线已更新为 {latest[:12]}。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        detail = " ".join(exc.cmd)
        stderr = (exc.stderr or "").strip()
        message = f"git 命令失败：{detail}（退出码 {exc.returncode}）\n{stderr}"
        print(message.rstrip(), file=sys.stderr)
        raise SystemExit(2) from None
