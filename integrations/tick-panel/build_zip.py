"""把 ``axdata_tick`` 插件目录打成可安装 ZIP（ZIP 根目录直接含 plugin.yaml）。

用法::

    python integrations/tick-panel/build_zip.py            # 输出到 build/axdata_tick.zip
    python integrations/tick-panel/build_zip.py -o out.zip
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

PLUGIN_NAME = "axdata_tick"
PLUGIN_DIR = Path(__file__).resolve().parent / PLUGIN_NAME


def build(output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(PLUGIN_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            archive.write(path, path.relative_to(PLUGIN_DIR).as_posix())
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 tick-stock-panel 数据源插件 ZIP")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "build" / f"{PLUGIN_NAME}.zip",
    )
    args = parser.parse_args()
    target = build(args.output)
    size = target.stat().st_size
    print(f"built {target} ({size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
