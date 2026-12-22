#!/usr/bin/env python3
"""
Sandbox entrypoint: copy PREDICTED.json from MAKEFUN_BOT_DIR to MAKEFUN_OUTPUT_DIR.
"""
import os
import shutil
import sys


def main() -> int:
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR", "/bot")
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")

    src = os.path.join(bot_dir, "PREDICTED.json")
    dst = os.path.join(output_dir, "PREDICTED.json")

    try:
        os.makedirs(output_dir, exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError as e:
        sys.stderr.write(f"Failed to copy PREDICTED.json: {e}\n")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
