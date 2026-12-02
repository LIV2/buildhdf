"""Decompress Unix ``compress`` (.Z, LZW) data.

The AmigaOS 3.2 floppies store catalogs and help files as ``.Z``. The 3.2
Installer unpacks them in ``(copyfiles ... (compression))``.

Format: magic 1F 9D, a flags byte (low 5 bits: maximum code width, 0x80:
block mode with CLEAR code 256), then LZW codes packed LSB-first. Codes start
at 9 bits and grow up to the maximum. When the width changes, the reader skips
to the end of the current group of 8 codes, as compress(1) does.
"""

from __future__ import annotations

MAGIC = b"\x1f\x9d"


class CompressError(ValueError):
    pass


def is_compressed(data: bytes) -> bool:
    return data[:2] == MAGIC


def decompress(data: bytes) -> bytes:
    if not is_compressed(data) or len(data) < 3:
        raise CompressError("not compress(1) data")
    flags = data[2]
    maxbits = flags & 0x1F
    block_mode = bool(flags & 0x80)
    if not 9 <= maxbits <= 16:
        raise CompressError(f"unsupported code width {maxbits}")

    out = bytearray()
    table_prefix: list[int] = [0] * (1 << maxbits)
    table_suffix = bytearray(1 << maxbits)
    for i in range(256):
        table_suffix[i] = i
    first_free = 257 if block_mode else 256
    free_ent = first_free
    n_bits = 9
    maxcode = (1 << n_bits) - 1

    bitpos = 3 * 8  # bit offset into data
    total_bits = len(data) * 8
    group_start = bitpos  # codes are read in groups of n_bits bytes
    oldcode = -1
    finchar = 0
    stack = bytearray()

    while True:
        # width change or CLEAR: skip to the end of the current n_bits-byte group
        if free_ent > maxcode and n_bits < maxbits:
            consumed = bitpos - group_start
            group = n_bits * 8
            if consumed % group:
                bitpos += group - consumed % group
            n_bits += 1
            maxcode = (1 << n_bits) - 1 if n_bits < maxbits else (1 << maxbits)
            group_start = bitpos
        if bitpos + n_bits > total_bits:
            break
        byte = bitpos >> 3
        chunk = int.from_bytes(data[byte : byte + 3], "little")
        code = (chunk >> (bitpos & 7)) & ((1 << n_bits) - 1)
        bitpos += n_bits

        if oldcode == -1:
            if code > 255:
                raise CompressError("corrupt input: first code is not a literal")
            finchar = oldcode = code
            out.append(code)
            continue
        if code == 256 and block_mode:
            consumed = bitpos - group_start
            group = n_bits * 8
            if consumed % group:
                bitpos += group - consumed % group
            free_ent = first_free - 1
            n_bits = 9
            maxcode = (1 << n_bits) - 1
            group_start = bitpos
            continue

        incode = code
        stack.clear()
        if code >= free_ent:
            if code > free_ent:
                raise CompressError("corrupt input: code out of range")
            stack.append(finchar)
            code = oldcode
        while code >= 256:
            stack.append(table_suffix[code])
            code = table_prefix[code]
        finchar = table_suffix[code]
        stack.append(finchar)
        stack.reverse()
        out += stack

        if free_ent < (1 << maxbits):
            table_prefix[free_ent] = oldcode
            table_suffix[free_ent] = finchar
            free_ent += 1
        oldcode = incode
    return bytes(out)
