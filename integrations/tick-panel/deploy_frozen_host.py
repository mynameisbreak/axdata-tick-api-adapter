"""把 AxData 的纯 Python 包部署进冻结宿主（如 TSP 桌面版）的 ``_internal``。

冻结宿主没有 pip，也不在 ``sys.path`` 上放源码目录，因此需要两步：

1. 把 ``axdata_core`` / ``axdata_source_tdx`` / ``axdata_source_tdx_ext``
   复制进 ``_internal``；
2. 为两个源包伪造 ``.dist-info``（``METADATA`` + ``entry_points.txt``），
   ``axdata_core`` 靠 entry point 发现 TDX Provider；缺少 dist-info 时
   会报「TDX 插件未安装或不可用」。

用法::

    python integrations/tick-panel/deploy_frozen_host.py "D:/TSP/_internal"
    python integrations/tick-panel/deploy_frozen_host.py "D:/TSP/_internal" --dry-run
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

PACKAGES: tuple[tuple[str, str, str, str], ...] = (
    ("axdata_core", "libs/axdata_core/axdata_core", "axdata-core", None),
    (
        "axdata_source_tdx",
        "packages/axdata-source-tdx/src/axdata_source_tdx",
        "axdata-source-tdx",
        "axdata_source_tdx.provider:provider",
    ),
    (
        "axdata_source_tdx_ext",
        "packages/axdata-source-tdx-ext/src/axdata_source_tdx_ext",
        "axdata-source-tdx-ext",
        "axdata_source_tdx_ext.provider:provider",
    ),
)


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {name for name in names if name == "__pycache__"}


def _dist_info(target: Path, package: str, dist_name: str, entry_point: str) -> Path:
    info = target / f"{package}-0.1.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    key = package.removeprefix("axdata_source_") or package
    (info / "entry_points.txt").write_text(
        f"[axdata.providers]\n{key} = {entry_point}\n", encoding="utf-8"
    )
    (info / "top_level.txt").write_text(package + "\n", encoding="utf-8")
    (info / "RECORD").write_text(
        f"{package}/axdata-provider.json,,\n{info.name}/METADATA,,\n"
        f"{info.name}/entry_points.txt,,\n{info.name}/top_level.txt,,\n",
        encoding="utf-8",
    )
    return info


def deploy(target: Path, *, dry_run: bool) -> list[str]:
    actions: list[str] = []
    for package, relative, dist_name, entry_point in PACKAGES:
        source = REPO_ROOT / relative
        if not source.is_dir():
            raise SystemExit(f"缺少源包目录：{source}")
        destination = target / package
        actions.append(f"copy {source} -> {destination}")
        if not dry_run:
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(source, destination, ignore=_ignore)
        if entry_point is not None:
            actions.append(f"write {target / (package + '-0.1.0.dist-info')}")
            if not dry_run:
                _dist_info(target, package, dist_name, entry_point)
    return actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="部署 AxData 纯 Python 包到冻结宿主")
    parser.add_argument("target", type=Path, help="冻结宿主的 _internal 目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印动作，不写文件")
    args = parser.parse_args(argv)
    target = args.target.resolve()
    if not target.is_dir():
        raise SystemExit(f"目标目录不存在：{target}")
    for action in deploy(target, dry_run=args.dry_run):
        print(action)
    if not args.dry_run:
        print("完成。重启宿主后，面板应能发现 axdata.source.tdx_external Provider。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
