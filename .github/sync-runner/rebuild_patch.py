from __future__ import annotations

import base64
import bz2
import hashlib
import subprocess
from pathlib import Path

PAYLOAD_BRANCH = "origin/agent/sync-payload-fix-03"
BASE64_ALPHABET = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
CHUNK_TARGETS = {
    0: "9efac326cf6187a581f83ab84b0681b619d9f00cfd85b9646040fc4183f98b76",
    1: "2a671942b32b635b3a0459329716e163d758b491fa1be2f921026bd0cab08215",
    2: "3293fe476c59cf930322d73031772cd39bde0b9b2026ca9563e63a7cf9d65a8c",
    3: "725877926671a0ee571264b39d73327a5f61bf7e3f29426c6ed254b9c1c0218d",
    4: "699c5b5364cd754f8efef294335c44b91b9adc1a55cb8b6afcd577ea5eb849b5",
}
PART_TARGETS = {
    0: "3468ef577e90b643e8402e697844cbed0fd1d0be1585f11a0d56ca60084c47ac",
    1: "ad641bc927d81bd10e6688ac8f83069fde38b54459c332952c9aee4fc7130fda",
    2: "1bc8b6c370ec0a4750aa7915e8a1ac8e68567d242631a1fe7200eee9ae906777",
    3: "04106cdd6444a931cf8f6ff397d22ec403f58a3d4e231cfc80be8996f2254e16",
    4: "0d6b6bd3455fe256edbdb3cd685b58ba638d9b913e388253743ee0ef807d5484",
    5: "36b357cbe24cafa08d249d0b76f758059f89f2f7ceccf4588314fda23f7918ac",
    6: "d0e4f7d25626767a19951886d6168715be29829173afe30f671761ec35ada062",
    7: "6f82c79bedcd0064205f17567ab76c6e451ae4d0da4ece215ed19ccf43c71200",
    8: "c34a1663e4ef081d580815f73b43b4c13c781a199e9878281d873fa4732ddf50",
    9: "4c78ad16a5ba32d86c9bd5476d9dd545d3c8d0870d7aaa405758ae2c181d9226",
}
PATCH_BZ2_TARGET = "f35c96824f349920c78e45f880808441e97350ad8dc0a83a2a22803171bc8e0e"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_show(path: str) -> bytes:
    return subprocess.check_output(["git", "show", f"{PAYLOAD_BRANCH}:{path}"])


def solve_one_edit(data: bytes, target: str, expected_len: int = 2000) -> bytes:
    if sha256(data) == target:
        return data
    if len(data) == expected_len:
        for pos in range(expected_len):
            previous = data[pos]
            for char in BASE64_ALPHABET:
                if char == previous:
                    continue
                candidate = data[:pos] + bytes((char,)) + data[pos + 1 :]
                if sha256(candidate) == target:
                    return candidate
    elif len(data) == expected_len - 1:
        for pos in range(expected_len):
            for char in BASE64_ALPHABET:
                candidate = data[:pos] + bytes((char,)) + data[pos:]
                if sha256(candidate) == target:
                    return candidate
    raise RuntimeError(f"Unable to repair chunk: length={len(data)}, sha256={sha256(data)}")


def rebuild_part_03() -> bytes:
    chunks = [
        git_show(f".github/sync-payload-fix/part-03-{index:02d}").rstrip(b"\r\n")
        for index in range(5)
    ]
    chunks[0] = solve_one_edit(chunks[0], CHUNK_TARGETS[0])

    chunk_1 = chunks[1]
    chunk_1 = chunk_1[:1740] + b"f" + chunk_1[1740:]
    chunk_1 = chunk_1[:1978] + b"Nlx5ysUpPK96zDiniOQ+0P"
    if sha256(chunk_1) != CHUNK_TARGETS[1]:
        raise RuntimeError(f"Chunk 1 repair failed: length={len(chunk_1)}, sha256={sha256(chunk_1)}")
    chunks[1] = chunk_1

    chunk_2 = bytearray(chunks[2])
    chunk_2[422] = ord("o")
    chunk_2[720] = ord("r")
    chunks[2] = solve_one_edit(bytes(chunk_2), CHUNK_TARGETS[2])

    chunk_3 = chunks[3]
    chunk_3 = chunk_3[:611] + b"mioqW1oeqJpa8wO11G" + chunk_3[611:]
    if sha256(chunk_3) != CHUNK_TARGETS[3]:
        raise RuntimeError(f"Chunk 3 repair failed: length={len(chunk_3)}, sha256={sha256(chunk_3)}")
    chunks[3] = chunk_3

    if sha256(chunks[4]) != CHUNK_TARGETS[4]:
        raise RuntimeError(f"Chunk 4 repair failed: length={len(chunks[4])}, sha256={sha256(chunks[4])}")

    rebuilt = b"".join(chunks)
    if len(rebuilt) != 10000 or sha256(rebuilt) != PART_TARGETS[3]:
        raise RuntimeError(f"Part 03 rebuild failed: length={len(rebuilt)}, sha256={sha256(rebuilt)}")
    return rebuilt


def main() -> None:
    parts: list[bytes] = []
    rebuilt_03 = rebuild_part_03()
    for index in range(10):
        data = rebuilt_03 if index == 3 else Path(f".github/sync-payload/part-{index:02d}").read_bytes()
        actual = sha256(data)
        if actual != PART_TARGETS[index]:
            raise RuntimeError(f"Part {index:02d} failed verification: {actual}")
        parts.append(data)

    encoded = b"".join(parts)
    if len(encoded) != 128940:
        raise RuntimeError(f"Unexpected Base64 payload length: {len(encoded)}")
    compressed = base64.b64decode(encoded, validate=True)
    if sha256(compressed) != PATCH_BZ2_TARGET:
        raise RuntimeError(f"Compressed patch hash mismatch: {sha256(compressed)}")
    patch = bz2.decompress(compressed)
    Path("/tmp/source.patch").write_bytes(patch)
    print(f"Verified patch: {len(patch)} bytes")


if __name__ == "__main__":
    main()
