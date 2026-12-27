#!/usr/bin/env python3
"""Generate a free 512 KiB PlayStation test BIOS that probes both SIO0 memory
card slots every frame.

Written from scratch with no Sony code, for testing live memory card eject,
reinsert, and multi-card swap on public runners.

On every VBlank the MIPS R3000A program:
  - increments a 32-bit frame counter at 0x80020000
  - selects Memory Card Slot 1 (JOY_CTRL = 0x0007) and Slot 2 (0x2007) in turn,
    sends a hardware Read Sector 0 sequence (0x81, 0x52, ...), and records:
      0x80020020 / 0x80020030: (b0 << 24) | (flag << 16) | (id1 << 8) | id2
      0x80020024 / 0x80020034: sector 0 bytes 0..7 (or zeroes when absent)
"""
import struct
import sys
from pathlib import Path

ZERO = 0
T0, T1, T2, T3, T4, T5, T6, T7 = 8, 9, 10, 11, 12, 13, 14, 15
S0, S1, S2 = 16, 17, 18


class MipsAsm:
    def __init__(self, base_addr):
        self.base = base_addr
        self.words = []
        self.labels = {}
        self.fixups = []

    def emit(self, word):
        self.words.append(word & 0xFFFFFFFF)

    def label(self, name):
        self.labels[name] = len(self.words)

    def nop(self):
        self.emit(0)

    def lui(self, rt, imm):
        self.emit((0x0F << 26) | (rt << 16) | (imm & 0xFFFF))

    def ori(self, rt, rs, imm):
        self.emit((0x0D << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF))

    def addiu(self, rt, rs, imm):
        self.emit((0x09 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF))

    def andi(self, rt, rs, imm):
        self.emit((0x0C << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF))

    def or_(self, rd, rs, rt):
        self.emit((rs << 21) | (rt << 16) | (rd << 11) | 0x25)

    def sll(self, rd, rt, sa):
        self.emit((rt << 16) | (rd << 11) | ((sa & 31) << 6))

    def lw(self, rt, off, rs):
        self.emit((0x23 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))
        self.nop()

    def lhu(self, rt, off, rs):
        self.emit((0x25 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))
        self.nop()

    def lbu(self, rt, off, rs):
        self.emit((0x24 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))
        self.nop()

    def sw(self, rt, off, rs):
        self.emit((0x2B << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))

    def sh(self, rt, off, rs):
        self.emit((0x29 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))

    def sb(self, rt, off, rs):
        self.emit((0x28 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF))

    def beq(self, rs, rt, target):
        idx = len(self.words)
        self.emit((0x04 << 26) | (rs << 21) | (rt << 16))
        self.fixups.append((idx, "branch", target))
        self.nop()

    def bne(self, rs, rt, target):
        idx = len(self.words)
        self.emit((0x05 << 26) | (rs << 21) | (rt << 16))
        self.fixups.append((idx, "branch", target))
        self.nop()

    def j(self, target):
        idx = len(self.words)
        self.emit(0x02 << 26)
        self.fixups.append((idx, "jump", target))
        self.nop()

    def jr(self, rs):
        self.emit((rs << 21) | 0x08)
        self.nop()

    def li32(self, rt, val):
        hi = (val >> 16) & 0xFFFF
        lo = val & 0xFFFF
        if hi == 0:
            self.ori(rt, ZERO, lo)
        elif lo == 0:
            self.lui(rt, hi)
        else:
            self.lui(rt, hi)
            self.ori(rt, rt, lo)

    def finish(self):
        for idx, kind, target in self.fixups:
            t = self.labels[target]
            if kind == "branch":
                self.words[idx] |= (t - (idx + 1)) & 0xFFFF
            else:
                self.words[idx] |= ((self.base + t * 4) >> 2) & 0x03FFFFFF
        return b"".join(struct.pack("<I", w) for w in self.words)


def build_bios() -> bytes:
    a = MipsAsm(0x80010000)

    def xfer(reg_out, byte_val, tag):
        if byte_val == 0:
            a.sb(ZERO, 0x1040, S0)
        else:
            a.ori(T1, ZERO, byte_val)
            a.sb(T1, 0x1040, S0)
        a.label(f"w_{tag}")
        a.lhu(T1, 0x1044, S0)
        a.andi(T1, T1, 0x0002)
        a.beq(T1, ZERO, f"w_{tag}")
        a.lbu(reg_out, 0x1040, S0)
        a.ori(T1, ZERO, 120)
        a.label(f"d_{tag}")
        a.addiu(T1, T1, -1)
        a.bne(T1, ZERO, f"d_{tag}")

    a.lui(S0, 0x1F80)
    a.lui(S1, 0x8002)
    a.ori(S2, ZERO, 0)
    a.li32(T0, 0x00000000)
    a.sw(T0, 0x1814, S0)
    a.li32(T0, 0x03000000)
    a.sw(T0, 0x1814, S0)

    a.label("loop")
    a.sw(ZERO, 0x1070, S0)
    a.label("vb")
    a.lw(T0, 0x1070, S0)
    a.andi(T0, T0, 1)
    a.beq(T0, ZERO, "vb")

    a.addiu(S2, S2, 1)
    a.sw(S2, 0, S1)

    for slot_idx, ctrl_sel, base_off in [(0, 0x0007, 0x20), (1, 0x2007, 0x30)]:
        p = f"s{slot_idx}"
        a.ori(T0, ZERO, 0x0040)
        a.sh(T0, 0x104A, S0)
        a.ori(T0, ZERO, 0x000D)
        a.sh(T0, 0x1048, S0)
        a.ori(T0, ZERO, 0x0088)
        a.sh(T0, 0x104E, S0)
        a.ori(T0, ZERO, ctrl_sel)
        a.sh(T0, 0x104A, S0)

        xfer(T4, 0x81, f"{p}_0")
        xfer(T5, 0x52, f"{p}_1")
        xfer(T6, 0x00, f"{p}_2")
        xfer(T7, 0x00, f"{p}_3")

        a.sll(T0, T4, 24)
        a.sll(T1, T5, 16)
        a.or_(T0, T0, T1)
        a.sll(T1, T6, 8)
        a.or_(T0, T0, T1)
        a.or_(T0, T0, T7)
        a.sw(T0, base_off, S1)

        a.ori(T1, ZERO, 0x5A)
        a.bne(T6, T1, f"{p}_abs")
        a.ori(T1, ZERO, 0x5D)
        a.bne(T7, T1, f"{p}_abs")

        for k in range(6):
            xfer(T2, 0x00, f"{p}_h{k}")
        for off in range(8):
            xfer(T0, 0x00, f"{p}_b{off}")
            a.sb(T0, base_off + 4 + off, S1)
        a.j(f"{p}_done")

        a.label(f"{p}_abs")
        a.sw(ZERO, base_off + 4, S1)
        a.sw(ZERO, base_off + 8, S1)

        a.label(f"{p}_done")
        a.sh(ZERO, 0x104A, S0)

    a.j("loop")

    code = a.finish()
    bios = bytearray(512 * 1024)
    code_off = 0x1000
    bios[code_off:code_off + len(code)] = code

    b = MipsAsm(0xBFC00000)
    b.li32(T0, 0xBFC00000 + code_off)
    b.li32(T1, 0x80010000)
    b.li32(T2, len(code))
    b.label("copy")
    b.lw(T3, 0, T0)
    b.sw(T3, 0, T1)
    b.addiu(T0, T0, 4)
    b.addiu(T1, T1, 4)
    b.addiu(T2, T2, -4)
    b.bne(T2, ZERO, "copy")
    b.li32(T0, 0x80010000)
    b.jr(T0)
    boot = b.finish()
    bios[0:len(boot)] = boot
    return bytes(bios)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: gen-memcard-bios.py <out-bios.bin>")
    Path(sys.argv[1]).write_bytes(build_bios())
