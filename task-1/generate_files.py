#!/usr/bin/env python3
"""Generate static dummy binary files with exact byte sizes.

Idempotent: files that already exist with the correct size are left untouched.
Files are written in 64 KiB chunks so large files are never held in RAM.
"""

import os
import random
from pathlib import Path

FILES_DIR = Path(__file__).resolve().parent / "files"
CHUNK = 64 * 1024

FILES = {
    "1kb.bin": 1 * 1024,          # 1024 bytes    = 1 KB
    "100kb.bin": 100 * 1024,      # 102400 bytes  = 100 KB
    "1mb.bin": 1024 * 1024,       # 1048576 bytes = 1 MB
    "10mb.bin": 10 * 1024 * 1024, # 10485760 bytes = 10 MB
}


def already_correct(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def generate_file(name: str, size: int) -> bool:
    path = FILES_DIR / name
    if already_correct(path, size):
        print(f"skip    {name} (exists, {size} bytes)")
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with open(path, "wb") as fh:
        while written < size:
            n = min(CHUNK, size - written)
            fh.write(random.randbytes(n))
            written += n
    print(f"created {name} ({size} bytes)")
    return True


def main() -> None:
    created_any = False
    for name, size in FILES.items():
        created_any |= generate_file(name, size)
    if not created_any:
        print("all files already present with exact sizes; nothing to do")


if __name__ == "__main__":
    main()