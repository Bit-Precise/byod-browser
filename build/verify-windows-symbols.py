"""Read-only, offline RSDS/PDB check for the Windows Chromium build.

Optionally resolve a module-relative address from a disposable test crash.
No dump, stack, build manifest, path or symbol is sent to a server.
"""

import argparse
import os
from pathlib import Path
import re
import struct
import subprocess
import uuid


def codeview(path):
    """Find the CodeView entry through the PE debug directory."""
    with path.open("rb") as binary:
        def read(offset, fmt):
            binary.seek(offset)
            return struct.unpack("<" + fmt, binary.read(struct.calcsize("<" + fmt)))

        pe, = read(0x3C, "I")
        signature, _, count, _, _, _, size, _ = read(pe, "4sHHIIIHH")
        magic, = read(pe + 24, "H")
        if signature != b"PE\0\0" or magic != 0x20B or count > 96:
            raise ValueError("expected a PE32+ image")
        rva, length = read(pe + 24 + 112 + 6 * 8, "II")
        for index in range(count):
            section = pe + 24 + size + index * 40
            address, raw_size, raw_offset = read(section + 12, "III")
            if not address <= rva < address + raw_size:
                continue
            if length > 4096 or rva - address + length > raw_size:
                raise ValueError("bad debug directory")
            for pos in range(0, length - 27, 28):
                kind, n, _, pointer = read(raw_offset + rva - address + pos + 12, "IIII")
                if kind == 2 and n >= 24:
                    tag, guid, age = read(pointer, "4s16sI")
                    if tag == b"RSDS":
                        return uuid.UUID(bytes_le=guid), age
    raise ValueError(f"missing RSDS record for {path.name}")


def verify(root, out, module, rva):
    bin_dir = root / "third_party/llvm-build/Release+Asserts/bin"
    image = out / module
    pdb = out / (module + ".pdb")
    guid, age = codeview(image)
    result = subprocess.check_output(
        [bin_dir / "llvm-pdbutil.exe", "dump", "-summary", pdb], text=True)
    pdb_guid = re.search(r"GUID:\s*(\{[^}]+\})", result)
    pdb_age = re.search(r"Age:\s*(\d+)", result)
    if not pdb_guid or not pdb_age or (guid, age) != (
            uuid.UUID(pdb_guid[1]), int(pdb_age[1])):
        raise ValueError(f"{module} PE and PDB mismatch")
    print(f"{module} GUID and age match")
    if rva is not None:
        env = dict(os.environ, _NT_SYMBOL_PATH="", _NT_ALT_SYMBOL_PATH="",
                   DEBUGINFOD_URLS="")
        lines = subprocess.check_output(
            [bin_dir / "llvm-symbolizer.exe", "--relative-address",
             "--obj=" + str(image), hex(rva)], text=True, env=env).splitlines()
        has_function = bool(lines and not lines[0].startswith("??"))
        has_line = any(re.search(r":[1-9]\d*:\d+$", line) for line in lines[1:])
        print(f"{module} function={has_function} source_line={has_line}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--browser-rva", type=lambda x: int(x, 0))
    parser.add_argument("--renderer-rva", type=lambda x: int(x, 0))
    args = parser.parse_args()
    verify(args.root, args.out, "chrome.dll", args.browser_rva)
    verify(args.root, args.out, "chrome_renderer.dll", args.renderer_rva)


if __name__ == "__main__":
    main()
