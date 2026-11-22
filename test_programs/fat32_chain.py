#!/usr/bin/env python3
"""Regression test: FAT32 cluster chains in the FAT32 library of the Monitor.

Covers directories whose last cluster is completely used (no end entry, the
end of the cluster chain ends the directory), the root directory, deleted and
long-name entries at the end of a cluster, changing directories and opening
files through such directories, the reserved upper 4 bits of FAT entries, all
end-of-chain values, FAT entries that cannot be part of a chain (0, 1, bad
cluster), files whose size is a multiple of the cluster size (reading,
rewriting, seeking to the end), files whose size is larger than their cluster
chain (FAT32$ERR_ILLEGAL_CLUS behind the end of the chain), broken and orphan
long-name records (also with the first byte 0x05), long names of up to 20
records, and the interplay of a dirty file handle with directory handles that
reach the end of their chain.

Every case runs at 1, 8, 16, 32 and 64 sectors per cluster on a freshly built
FAT32 image. A case passes if the results of all calls, the registers and the
stack pointer, the listed names and sizes, the bytes of written files on the
image and the SD card access log of the emulator are as expected: no failed
or ignored block command, no read outside the boot area, the first FAT and
the allocated clusters, and no write outside the sectors the case may change.

Run:      python3 test_programs/fat32_chain.py [--jobs N]
Options:  --spc 1,8,...    sectors per cluster (default 1,8,16,32,64)
          --case S1,S2,... cases (default: all, see CASES)
          --fat32 FILE     test another fat32_library.asm instead of the one
                           in monitor/ (the rest of the Monitor stays as is)
          --keep DIR       keep images, testbeds, outputs and SD logs in DIR
Requires: cc, perl. The assembler, the emulator and the Monitor are built from
the sources of this repository into a temporary directory; nothing in the
repository is changed.

For MiSTer2MEGA65 and its ports of work by the MiSTer development team.
QNICE-FPGA test, 2026, licensed under GPL v3.
"""

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from multiprocessing import Pool

QNICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME = os.path.join(QNICE, "test_programs", "fat32_chain.asm")

SECTOR = 512
EOF = 0xEEEE
ERR_ILLEGAL_CLUS = 0xEE17
ERR_DIRNOTFOUND = 0xEE19
ERR_FILENOTFOUND = 0xEE20
FA_DEFAULT = 0x35
EMU_TIMEOUT = 60                # seconds; a case needs about one


# ---------------------------------------------------------------------------
# Build: assembler, emulator and Monitor into a temporary directory
# ---------------------------------------------------------------------------

def run(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True,
                          timeout=kw.pop("timeout", 300), **kw)


def preprocess(source, target, includes=()):
    cmd = ["cc", "-xc", "-E"]
    for d in includes:
        cmd += ["-I", d]
    pre = run(cmd + [source])
    with open(target, "w") as f:
        f.write("\n".join(l for l in pre.stdout.splitlines()
                          if not l.startswith("#")) + "\n")


def build(work, fat32):
    tools = os.path.join(work, "tools")
    os.makedirs(tools)
    qasm = os.path.join(tools, "qasm")
    run(["cc", os.path.join(QNICE, "assembler", "qasm.c"), "-o", qasm])

    # the emulator includes ../dist_kit/sysdef.h, which is generated
    src = os.path.join(work, "src")
    os.makedirs(os.path.join(src, "dist_kit"))
    shutil.copytree(os.path.join(QNICE, "emulator"), os.path.join(src, "emulator"),
                    ignore=shutil.ignore_patterns("qnice", "qnice-vga", "*.o"))
    run(["perl", os.path.join(QNICE, "monitor", "sysdef2header.pl"),
         os.path.join(QNICE, "monitor", "sysdef.asm"),
         os.path.join(src, "dist_kit", "sysdef.h")])
    emu = os.path.join(tools, "qnice")
    edir = os.path.join(src, "emulator")
    cmd = ["cc", "qnice.c", "uart.c", "sd.c", "timer.c", "-O2",
           "-DUSE_SD", "-DUSE_UART", "-DUSE_TIMER",
           "-UUSE_VGA", "-UUSE_IDE", "-U__EMSCRIPTEN__", "-UDEBUG", "-o", emu]
    if sys.platform.startswith("linux"):
        cmd.append("-lpthread")
    run(cmd, cwd=edir)

    # the Monitor, optionally with another fat32_library.asm
    mon_src = os.path.join(work, "monitor_src")
    shutil.copytree(os.path.join(QNICE, "monitor"), mon_src,
                    ignore=shutil.ignore_patterns("*.out", "*.lis", "*.rom", "*.def"))
    if fat32:
        shutil.copyfile(fat32, os.path.join(mon_src, "fat32_library.asm"))
    mon = os.path.join(work, "monitor")
    os.makedirs(mon)
    preprocess(os.path.join(mon_src, "monitor.asm"), os.path.join(mon, "monitor.asm"))
    r = subprocess.run([qasm, "monitor.asm", "monitor.out"], cwd=mon,
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or not os.path.exists(os.path.join(mon, "monitor.def")):
        raise RuntimeError("Monitor assembly failed:\n" + r.stdout + r.stderr)
    return dict(qasm=qasm, emu=emu, monitor=os.path.join(mon, "monitor.out"),
                mondef=os.path.join(mon, "monitor.def"),
                sysdef=os.path.join(QNICE, "monitor", "sysdef.asm"))


# ---------------------------------------------------------------------------
# FAT32 image builder
# ---------------------------------------------------------------------------

PART_START = 2048
RSVD = 32
NUM_FATS = 2
MIN_CLUSTERS = 65600            # above the FAT32 minimum of 65525 clusters


def lfn_checksum(short11):
    s = 0
    for c in short11:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def sfn_bytes(name, ext):
    return name.ljust(8)[:8].encode("ascii") + ext.ljust(3)[:3].encode("ascii")


def dirent(short11, attr, cluster, size):
    return (short11 + bytes([attr]) + b"\x00" * 8 +
            struct.pack("<H", (cluster >> 16) & 0xFFFF) + b"\x00" * 4 +
            struct.pack("<H", cluster & 0xFFFF) + struct.pack("<I", size))


def lfn_entries(longname, short11):
    """The long-name records of longname in the order they are on the medium."""
    chk = lfn_checksum(short11)
    units = [ord(c) for c in longname]
    n = -(-len(units) // 13)
    units = units + [0x0000] if len(units) % 13 else units
    units = units + [0xFFFF] * (n * 13 - len(units))
    recs = []
    for seq in range(1, n + 1):
        part = units[(seq - 1) * 13: seq * 13]
        b = bytearray(32)
        b[0] = seq | (0x40 if seq == n else 0)
        for i in range(5):
            struct.pack_into("<H", b, 1 + 2 * i, part[i])
        b[11] = 0x0F
        b[13] = chk
        for i in range(6):
            struct.pack_into("<H", b, 14 + 2 * i, part[5 + i])
        for i in range(2):
            struct.pack_into("<H", b, 28 + 2 * i, part[11 + i])
        recs.append(bytes(b))
    return list(reversed(recs))


def sfn_display(short11):
    """The name as FAT32$DIR_LIST returns a short name (no lower case flags)."""
    name = short11[:8].decode("ascii").rstrip(" ")
    ext = short11[8:].decode("ascii").rstrip(" ")
    return name + ("." + ext if ext else "")


class Dir:
    """A directory: its 32-byte records and the entries that FAT32$DIR_LIST
    returns with the filter FAT32$FA_DEFAULT, as (name, size)."""

    def __init__(self, img, nclus, parent=None, fragmented=False, links=None,
                 end=0x0FFFFFFF, last_link=None):
        self.img = img
        self.nclus = nclus
        self.chain = img.alloc(nclus, fragmented)
        self.cluster = self.chain[0]
        self.links = links
        self.end = end
        self.last_link = last_link
        self.recs = []
        self.expect = []
        self.parent = parent
        if parent is not None:
            self.add_raw(dirent(b".          ", 0x10, self.cluster, 0), (".", 0))
            pc = 0 if parent.parent is None else parent.cluster
            self.add_raw(dirent(b"..         ", 0x10, pc, 0), ("..", 0))
        img.dirs.append(self)

    @property
    def capacity(self):
        return self.nclus * self.img.spc * 16

    def free(self):
        return self.capacity - len(self.recs)

    def add_raw(self, rec, expect=None):
        assert len(rec) == 32
        self.recs.append(rec)
        if expect is not None:
            self.expect.append(expect)

    def add_entry(self, longname, short_name, short_ext, attr, cluster, size):
        s11 = sfn_bytes(short_name, short_ext)
        for r in (lfn_entries(longname, s11) if longname else []):
            self.add_raw(r)
        self.add_raw(dirent(s11, attr, cluster, size),
                     (longname if longname else sfn_display(s11), size))

    def add_deleted(self, longname, short_name, short_ext):
        s11 = sfn_bytes(short_name, short_ext)
        recs = lfn_entries(longname, s11) if longname else []
        for r in recs + [dirent(s11, 0x20, 0, 0)]:
            self.add_raw(b"\xE5" + r[1:])

    def pad_filler(self, leave=0, prefix="P"):
        i = 0
        while self.free() > leave:
            self.add_entry(None, "%s%05d" % (prefix, i), "BIN", 0x20, 0, 0)
            i += 1

    def fill_long(self, leave=0, prefix="file", width=1):
        """Long-named entries of width records each, then short-named ones,
        until exactly `leave` records are free."""
        i = 0
        while self.free() - (width + 1) >= leave:
            base = "%s_%04d" % (prefix, i)
            name = (base + "_" + "x" * (13 * width))[:13 * width - 1]
            self.add_entry(name, "F%06d" % self.img.counter(), "BIN", 0x20, 0, 0)
            i += 1
        self.pad_filler(leave)

    def content(self):
        data = b"".join(self.recs)
        assert len(data) <= self.capacity * 32, "directory overflow"
        return data.ljust(self.capacity * 32, b"\x00")


class Image:
    def __init__(self, spc, tailfile=0, root_clus=1):
        self.spc = spc
        self.clusters = MIN_CLUSTERS
        self.fatsz = -(-(self.clusters + 2) * 4 // SECTOR)
        self.total = RSVD + NUM_FATS * self.fatsz + self.clusters * spc
        self.fat_start = PART_START + RSVD
        self.data_start = self.fat_start + NUM_FATS * self.fatsz
        self.fat = {}
        self.next_free = 2
        self.dirs = []
        self.files = {}
        self._ctr = 0
        self.tailfile = tailfile
        self.root = Dir(self, root_clus)

    def counter(self):
        self._ctr += 1
        return self._ctr

    @property
    def cbytes(self):
        return self.spc * SECTOR

    def clus_lba(self, c):
        return self.data_start + (c - 2) * self.spc

    def alloc(self, n, fragmented=False):
        if not fragmented:
            chain = list(range(self.next_free, self.next_free + n))
            self.next_free += n
            return chain
        base = self.next_free
        cand = [base + 3 * i for i in range(n)]
        self.next_free = base + 3 * n
        return cand[::2][::-1] + cand[1::2]

    def link(self, chain, masks=None, end=0x0FFFFFFF, last_link=None):
        """Link the chain; masks: upper 4 bits for the links; last_link: raw
        value instead of the link to the last cluster (a broken chain)."""
        for i, (a, b) in enumerate(zip(chain, chain[1:])):
            m = masks[i % len(masks)] if masks else 0
            self.fat[a] = (m & 0xF0000000) | b
        self.fat[chain[-1]] = end
        if last_link is not None:
            self.fat[chain[-2]] = last_link
            del self.fat[chain[-1]]

    def add_file(self, key, parent, longname, sname, sext, data, nclus=None,
                 size=None, fragmented=False, masks=None, end=0x0FFFFFFF,
                 last_link=None):
        if nclus is None:
            nclus = max(1, -(-len(data) // self.cbytes))
        chain = self.alloc(nclus, fragmented)
        self.link(chain, masks, end, last_link)
        sz = len(data) if size is None else size
        parent.add_entry(longname, sname, sext, 0x20, chain[0], sz)
        self.files[key] = dict(chain=chain if last_link is None else chain[:-1],
                               size=sz, data=data)
        return self.files[key]

    def add_dir(self, parent, longname, sname, nclus, **kw):
        d = Dir(self, nclus, parent, **kw)
        parent.add_entry(longname, sname, "", 0x10, d.cluster, 0)
        return d

    def classify(self, lba):
        if lba >= PART_START + self.total:
            return "beyond"
        if lba < self.fat_start:
            return "boot"
        if lba < self.fat_start + self.fatsz:
            return "fat1"
        if lba < self.data_start:
            return "fat2"
        c = (lba - self.data_start) // self.spc + 2
        return "alloc" if c in self.alloc_set else "free"

    def file_lbas(self, key):
        out = []
        for c in self.files[key]["chain"]:
            out.extend(range(self.clus_lba(c), self.clus_lba(c) + self.spc))
        return set(out)

    def write(self, path):
        cb = self.cbytes
        for d in self.dirs:
            self.link(d.chain, d.links, d.end, d.last_link)
        if self.tailfile:
            # occupy the last clusters, so that the end of the FATs is in use
            first = self.clusters + 2 - self.tailfile
            chain = list(range(first, self.clusters + 2))
            self.link(chain)
            self.root.add_entry("tailfile.bin", "TAILFILE", "BIN", 0x20,
                                chain[0], len(chain) * cb)
        self.alloc_set = set(c for c in self.fat if c >= 2)
        fat = bytearray(self.fatsz * SECTOR)
        struct.pack_into("<I", fat, 0, 0x0FFFFFF8)
        struct.pack_into("<I", fat, 4, 0x0FFFFFFF)
        for c, v in self.fat.items():
            struct.pack_into("<I", fat, c * 4, v & 0xFFFFFFFF)

        bs = bytearray(SECTOR)
        bs[0:3] = b"\xEB\x58\x90"
        bs[3:11] = b"QNICETST"
        struct.pack_into("<H", bs, 11, SECTOR)
        bs[13] = self.spc
        struct.pack_into("<H", bs, 14, RSVD)
        bs[16] = NUM_FATS
        bs[21] = 0xF8
        struct.pack_into("<H", bs, 24, 63)
        struct.pack_into("<H", bs, 26, 255)
        struct.pack_into("<I", bs, 28, PART_START)
        struct.pack_into("<I", bs, 32, self.total)
        struct.pack_into("<I", bs, 36, self.fatsz)
        struct.pack_into("<I", bs, 44, self.root.cluster)
        struct.pack_into("<H", bs, 48, 1)
        struct.pack_into("<H", bs, 50, 6)
        bs[64] = 0x80
        bs[66] = 0x29
        struct.pack_into("<I", bs, 67, 0x12345678)
        bs[71:82] = b"CHAINTEST  "
        bs[82:90] = b"FAT32   "
        struct.pack_into("<H", bs, 510, 0xAA55)

        fsinfo = bytearray(SECTOR)
        struct.pack_into("<I", fsinfo, 0, 0x41615252)
        struct.pack_into("<I", fsinfo, 484, 0x61417272)
        struct.pack_into("<I", fsinfo, 488, 0xFFFFFFFF)
        struct.pack_into("<I", fsinfo, 492, 0xFFFFFFFF)
        struct.pack_into("<H", fsinfo, 510, 0xAA55)

        mbr = bytearray(SECTOR)
        mbr[446:462] = (bytes([0x00, 0x01, 0x01, 0x00, 0x0C, 0xFE, 0xFF, 0xFF]) +
                        struct.pack("<I", PART_START) + struct.pack("<I", self.total))
        struct.pack_into("<H", mbr, 510, 0xAA55)

        with open(path, "wb") as f:
            f.truncate((PART_START + self.total) * SECTOR)

            def put(lba, data):
                f.seek(lba * SECTOR)
                f.write(data)

            put(0, mbr)
            put(PART_START, bs)
            put(PART_START + 1, fsinfo)
            put(PART_START + 6, bs)
            put(PART_START + 7, fsinfo)
            for i in range(NUM_FATS):
                put(self.fat_start + i * self.fatsz, fat)
            for d in self.dirs:
                data = d.content()
                for i, c in enumerate(d.chain):
                    put(self.clus_lba(c), data[i * cb:(i + 1) * cb])
            for fl in self.files.values():
                for i, c in enumerate(fl["chain"]):
                    put(self.clus_lba(c), fl["data"][i * cb:(i + 1) * cb])

    def read_file(self, path, key, nbytes):
        out = bytearray()
        with open(path, "rb") as fh:
            for c in self.files[key]["chain"]:
                fh.seek(self.clus_lba(c) * SECTOR)
                out += fh.read(self.cbytes)
        return bytes(out[:nbytes])


# ---------------------------------------------------------------------------
# Testbeds: a list of operations, each with its expected result
# ---------------------------------------------------------------------------

def pattern(n, step, seed):
    return bytes(((seed + i * step) & 0xFF) for i in range(n))


def fletcher(data):
    s1 = s2 = 0
    for b in data:
        s1 = (s1 + b) & 0xFFFF
        s2 = (s2 + s1) & 0xFFFF
    return s1, s2


class Prog:
    def __init__(self):
        self.ops = []
        self.strings = {}

    def s(self, text):
        if text not in self.strings:
            self.strings[text] = "STR_P%d" % len(self.strings)
        return self.strings[text]

    # operations; expectations describe a correct FAT32 implementation
    def mount(self):
        self.ops.append(("mount", (), None))

    def cd(self, path, err=0):
        self.ops.append(("cd", (path,), err))

    def od(self, fh):
        self.ops.append(("od", (fh,), None))

    def ls(self, fh, names, end=0, extra=3):
        self.ops.append(("list", (fh, extra), (names, end)))

    def fopen(self, fh, path, err=0):
        self.ops.append(("fopen", (fh, path), err))

    def fread(self, fh, n, data, status):
        self.ops.append(("fread", (fh, n), (data, status)))

    def fwrite(self, fh, n, step, seed, written, status):
        self.ops.append(("fwrite", (fh, n, step, seed), (written, status)))

    def fseek(self, fh, pos, err=0):
        self.ops.append(("fseek", (fh, pos), err))

    def fclose(self, fh):
        self.ops.append(("fclose", (fh,), None))

    def fdh(self, fh, **state):
        """State of a handle: sector, index, access (position), owner (of
        the sector buffer: 0 = nobody, 1 = this handle, 2 = another one)."""
        self.ops.append(("fdh", (fh,), state))

    def asm(self, build):
        out = ['#include "%s"' % build["sysdef"], '#include "%s"' % build["mondef"],
               "", "                .ORG    0x8000", ""]

        def setp(var, val):
            out.append("                MOVE    %s, R0" % var)
            out.append("                MOVE    %s, @R0" % val)

        for kind, args, _ in self.ops:
            if kind == "cd":
                setp("P_PATH", self.s(args[0]))
            elif kind in ("od", "fclose", "fdh"):
                setp("P_FH", "FH%d" % args[0])
            elif kind == "list":
                setp("P_FH", "FH%d" % args[0])
                setp("P_EXTRA", "%d" % args[1])
                setp("P_FILT", "0x%04X" % FA_DEFAULT)
            elif kind == "fopen":
                setp("P_FH", "FH%d" % args[0])
                setp("P_PATH", self.s(args[1]))
            elif kind in ("fread", "fwrite", "fseek"):
                setp("P_FH", "FH%d" % args[0])
                setp("P_NLO", "0x%04X" % (args[1] & 0xFFFF))
                setp("P_NHI", "0x%04X" % (args[1] >> 16))
                if kind == "fwrite":
                    setp("P_STEP", "%d" % args[2])
                    setp("P_SEED", "%d" % args[3])
            out.append("                RSUB    OP_%s, 1" % kind.upper())
        out += ["                MOVE    STR_DONE, R8",
                "                SYSCALL(puts, 1)",
                "                SYSCALL(exit, 1)", "",
                '#include "%s"' % RUNTIME]
        for text, lab in self.strings.items():
            out.append('%-15s .ASCII_W "%s"' % (lab, text))
        return "\n".join(out) + "\n"


LINE_RE = re.compile(r"^(MNT|CD|OD|E|LEND|LX|LREG|FO|FR|FW|FS|FC|FDH|DONE)\b(.*)$")


def parse(text):
    recs = []
    for raw in text.replace("\r", "").split("\n"):
        m = LINE_RE.match(raw)
        if not m:
            continue
        tag, rest = m.group(1), m.group(2)
        if tag == "E":
            parts = rest.split(" ", 4)
            recs.append(("E", int(parts[1], 16), int(parts[2], 16),
                         int(parts[3], 16), parts[4] if len(parts) > 4 else ""))
        elif tag == "DONE":
            recs.append(("DONE",))
        else:
            recs.append(tuple([tag] + [int(x, 16) for x in rest.split()]))
    return recs


def judge(prog, recs):
    dev = []
    i = 0

    def take(tag):
        nonlocal i
        if i < len(recs) and recs[i][0] == tag:
            i += 1
            return recs[i - 1]
        return None

    for n, (kind, args, exp) in enumerate(prog.ops):
        lab = "op%d %s" % (n, kind)
        if kind == "mount":
            r = take("MNT")
            if not r or r[1] != 0:
                return dev + ["%s failed %s" % (lab, r)]
        elif kind == "cd":
            r = take("CD")
            if not r:
                return dev + ["%s: no result (program died?)" % lab]
            # FAT32$CD does not preserve R12 (bit 1 of regbad): not checked
            if r[1] != exp or (r[2] & ~2) != 0:
                dev.append("%s %s: err %04X, want %04X, regbad %d" % (lab, args[0], r[1], exp, r[2]))
        elif kind == "od":
            r = take("OD")
            if not r or r[1] != 0:
                dev.append("%s: %s" % (lab, r))
        elif kind == "list":
            names = []
            while i < len(recs) and recs[i][0] == "E":
                names.append((recs[i][4], (recs[i][2] << 16) | recs[i][3]))
                i += 1
            r = take("LEND")
            xs = []
            while i < len(recs) and recs[i][0] == "LX":
                xs.append(recs[i])
                i += 1
            rr = take("LREG")
            want, end = exp
            if names != want:
                k = 0
                while k < min(len(names), len(want)) and names[k] == want[k]:
                    k += 1
                dev.append("%s: names differ at #%d (got %d, want %d): got %r, want %r" % (
                    lab, k, len(names), len(want), names[k] if k < len(names) else None,
                    want[k] if k < len(want) else None))
            if not r:
                return dev + ["%s: no end (program died?)" % lab]
            if r[1] != 0 or r[2] != end:
                dev.append("%s: end R10=%04X R11=%04X, want 0000/%04X" % (lab, r[1], r[2], end))
            if len(xs) != args[1]:
                dev.append("%s: %d calls after the end, want %d" % (lab, len(xs), args[1]))
            for x in xs:
                if x[1] != 0 or x[2] != end:
                    dev.append("%s: call after the end R10=%04X R11=%04X, want 0000/%04X" % (
                        lab, x[1], x[2], end))
                    break
            if not rr or rr[1] != 0:
                dev.append("%s: register/stack violations %s" % (lab, rr))
        elif kind == "fopen":
            r = take("FO")
            if not r:
                return dev + ["%s: no result" % lab]
            # FAT32$FILE_OPEN does not return the handle in R9 on an error
            # (bit 2 of regbad): not checked then
            rb = r[2] & ~(4 if r[1] != 0 else 0)
            if r[1] != exp or rb != 0:
                dev.append("%s %s: err %04X, want %04X, regbad %d" % (lab, args[1], r[1], exp, r[2]))
        elif kind == "fread":
            r = take("FR")
            if not r:
                return dev + ["%s: no result" % lab]
            cnt = (r[1] << 16) | r[2]
            data, status = exp
            s1, s2 = fletcher(data)
            if cnt != len(data) or r[3] != status or r[4] != s1 or r[5] != s2:
                dev.append("%s: %d bytes, status %04X, sums %04X/%04X; want %d bytes, "
                           "status %04X, sums %04X/%04X" % (lab, cnt, r[3], r[4], r[5],
                                                           len(data), status, s1, s2))
            if r[6] != 0:
                dev.append("%s: register/stack violations %d" % (lab, r[6]))
        elif kind == "fwrite":
            r = take("FW")
            if not r:
                return dev + ["%s: no result" % lab]
            cnt = (r[1] << 16) | r[2]
            if (cnt, r[3]) != exp:
                dev.append("%s: wrote %d, status %04X; want %d, status %04X" % (
                    lab, cnt, r[3], exp[0], exp[1]))
            if r[4] != 0:
                dev.append("%s: register/stack violations %d" % (lab, r[4]))
        elif kind == "fseek":
            r = take("FS")
            if not r:
                return dev + ["%s: no result" % lab]
            if r[1] != exp or r[2] != 0:
                dev.append("%s to %d: err %04X, want %04X, regbad %d" % (lab, args[1], r[1], exp, r[2]))
        elif kind == "fclose":
            r = take("FC")
            if not r or r[1] != 0:
                dev.append("%s: %s" % (lab, r))
        elif kind == "fdh":
            r = take("FDH")
            if not r:
                return dev + ["%s: no result" % lab]
            got = dict(sector=r[3], index=r[4], access=(r[5] << 16) | r[6], owner=r[8])
            for key, want in exp.items():
                if got[key] != want:
                    dev.append("%s: %s %d, want %d" % (lab, key, got[key], want))
    if not take("DONE"):
        dev.append("the testbed did not reach its end")
    return dev


def judge_access(img, log, writable):
    dev = []
    errors, stray, writes = [], [], []
    for op, lba in log:
        if op == "RESET":
            continue
        if op in ("RERR", "WERR", "IGN_R", "IGN_W"):
            errors.append("%s %08X" % (op, lba))
            continue
        c = img.classify(lba)
        if op == "R" and c not in ("boot", "fat1", "alloc"):
            stray.append("R %08X (%s)" % (lba, c))
        if op == "W" and lba not in writable:
            writes.append("W %08X (%s)" % (lba, c))
    if errors:
        dev.append("SD card errors: %d, first: %s" % (len(errors), ", ".join(errors[:3])))
    if stray:
        dev.append("reads outside of the volume data: %d, first: %s" % (len(stray), ", ".join(stray[:3])))
    if writes:
        dev.append("unexpected writes: %d, first: %s" % (len(writes), ", ".join(writes[:3])))
    return dev


# ---------------------------------------------------------------------------
# Cases: each returns (image, testbed, writable LBAs, [(file key, bytes)])
# ---------------------------------------------------------------------------

def case_s1(spc):
    """Subdirectories whose chain is exactly full: 1, 3 and 3 fragmented clusters."""
    im = Image(spc)
    d1 = im.add_dir(im.root, "full_one", "FULL1", 1)
    d1.fill_long(0, prefix="one", width=1)
    d3 = im.add_dir(im.root, "full_three", "FULL3", 3)
    d3.fill_long(0, prefix="three", width=2)
    df = im.add_dir(im.root, "full_frag", "FULLF", 3, fragmented=True)
    df.fill_long(0, prefix="frag", width=1)
    p = Prog()
    p.mount()
    for path, d in (("/full_one", d1), ("/full_three", d3), ("/full_frag", df)):
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect)
        p.fdh(0, sector=spc - 1, index=SECTOR, owner=0)
    return im, p, set(), []


def case_s1t(spc):
    """As S1, with the end of the FATs in use."""
    im = Image(spc, tailfile=25000)
    d3 = im.add_dir(im.root, "full_three", "FULL3", 3)
    d3.fill_long(0, prefix="three", width=1)
    p = Prog()
    p.mount()
    p.cd("/full_three")
    p.od(0)
    p.ls(0, d3.expect)
    return im, p, set(), []


def case_s2(spc):
    """Directories with free records at their end (regular end entry)."""
    im = Image(spc)
    dn = im.add_dir(im.root, "normal_dir", "NORMAL", 3)
    dn.fill_long(5, prefix="norm", width=1)
    d1 = im.add_dir(im.root, "one_free", "ONEFREE", 1)
    d1.fill_long(1, prefix="onefree", width=1)
    p = Prog()
    p.mount()
    p.od(0)
    p.ls(0, im.root.expect)
    for path, d in (("/normal_dir", dn), ("/one_free", d1)):
        p.cd(path)
        p.od(1)
        p.ls(1, d.expect)
    return im, p, set(), []


def case_s3(spc):
    """Root directory whose chain (2 clusters) is exactly full."""
    im = Image(spc, root_clus=2)
    sub = im.add_dir(im.root, "sub", "SUB", 1)
    sub.fill_long(sub.capacity - 4, prefix="s")
    im.root.fill_long(0, prefix="root", width=1)
    p = Prog()
    p.mount()
    p.od(0)
    p.ls(0, im.root.expect)
    p.cd("/sub")
    p.cd("/nonexist", ERR_DIRNOTFOUND)
    p.fopen(1, "/nofile.txt", ERR_FILENOTFOUND)
    p.cd("/")
    p.od(2)
    p.ls(2, im.root.expect, extra=1)
    return im, p, set(), []


def case_s4(spc):
    """Full directories ending with deleted records, a long name across the
    boundary of two clusters, a long name of 16 records (1 sector per cluster)."""
    im = Image(spc)
    dd = im.add_dir(im.root, "full_del", "FULLDEL", 2)
    dd.fill_long(3, prefix="del", width=1)
    dd.add_deleted("deleted_file", "DELX", "BIN")
    dd.add_deleted(None, "DELY", "BIN")
    dl = im.add_dir(im.root, "full_lfn", "FULLLFN", 3)
    target = 2 * spc * 16 - 1
    dl.fill_long(dl.capacity - target, prefix="lfn", width=1)
    dl.add_entry("straddle_file_name_xx.bin", "STRADDLE", "BIN", 0x20, 0, 0)
    dl.fill_long(0, prefix="lfnb", width=1)
    dirs = [("/full_del", dd), ("/full_lfn", dl)]
    if spc == 1:
        dz = im.add_dir(im.root, "last_lfn", "LASTLFN", 2)
        dz.fill_long(17, prefix="z", width=1)
        name = ("last_file_with_a_very_long_name_" * 8)[:16 * 13 - 1]
        dz.add_entry(name, "LASTLFN", "BIN", 0x20, 0, 0)
        dirs.append(("/last_lfn", dz))
    p = Prog()
    p.mount()
    for path, d in dirs:
        assert d.free() == 0
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect)
    return im, p, set(), []


def case_s5(spc):
    """Changing directories and opening files through full directories."""
    im = Image(spc)
    ds = im.add_dir(im.root, "full_sub", "FULLS", 1)
    ds.fill_long(5, prefix="fs", width=1)
    lastdata = pattern(3000, 3, 9)
    im.add_file("last", ds, "zz_last_file.bin", "ZZLAST", "BIN", lastdata)
    lastsub = im.add_dir(ds, "lastsub_dir", "LASTSUB", 1)
    assert ds.free() == 0
    innerdata = pattern(1234, 11, 2)
    im.add_file("inner", lastsub, "inner.bin", "INNER", "BIN", innerdata)
    dfu = im.add_dir(im.root, "full_file", "FULLFI", 1)
    dfu.fill_long(3, prefix="ff", width=1)
    finaldata = pattern(777, 5, 4)
    im.add_file("final", dfu, "zz_final_file.bin", "ZZFINAL", "BIN", finaldata)
    assert dfu.free() == 0
    p = Prog()
    p.mount()
    p.cd("/full_sub/lastsub_dir")
    p.od(0)
    p.ls(0, lastsub.expect, extra=2)
    p.fopen(1, "/full_sub/lastsub_dir/inner.bin")
    p.fread(1, 0xFFFFFFFF, innerdata, EOF)
    p.fopen(2, "/full_sub/zz_last_file.bin")
    p.fread(2, 0xFFFFFFFF, lastdata, EOF)
    p.cd("/full_sub/nope", ERR_DIRNOTFOUND)
    p.cd("/full_sub/nope/deeper", ERR_DIRNOTFOUND)
    p.fopen(3, "/full_sub/nope.txt", ERR_FILENOTFOUND)
    p.fopen(3, "/full_file/zz_final_file.bin")
    p.fread(3, 0xFFFFFFFF, finaldata, EOF)
    p.fopen(0, "/full_file/missing.bin", ERR_FILENOTFOUND)
    p.cd("/full_file")
    p.fopen(0, "missing2.bin", ERR_FILENOTFOUND)
    p.fopen(0, "zz_final_file.bin")
    p.fread(0, 0xFFFFFFFF, finaldata, EOF)
    return im, p, set(), []


def case_s6(spc):
    """Reserved upper 4 bits in the links and every end-of-chain value."""
    im = Image(spc)
    dirs = []
    for nm, sn, end in (("eoc_f8", "EOCF8", 0x0FFFFFF8), ("eoc_fe", "EOCFE", 0x0FFFFFFE),
                        ("eoc_ff", "EOCFF", 0x0FFFFFFF), ("eoc_all1", "EOCALL1", 0xFFFFFFFF)):
        d = im.add_dir(im.root, nm, sn, 3, links=[0xF0000000, 0x10000000], end=end)
        d.fill_long(0, prefix=nm, width=1)
        dirs.append(("/" + nm, d))
    dn = im.add_dir(im.root, "norm_mask", "NORMMSK", 3, links=[0xF0000000, 0x80000000])
    dn.fill_long(5, prefix="nm", width=1)
    dirs.append(("/norm_mask", dn))
    mdata = pattern(3 * im.cbytes + 100, 13, 7)
    im.add_file("mask", im.root, "maskfile.bin", "MASKFILE", "BIN", mdata,
                fragmented=True, masks=[0xF0000000, 0x70000000, 0x10000000],
                end=0xFFFFFFFF)
    p = Prog()
    p.mount()
    for path, d in dirs:
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect, extra=2)
    p.fopen(1, "/maskfile.bin")
    p.fread(1, 0xFFFFFFFF, mdata, EOF)
    return im, p, set(), []


def case_s7a(spc):
    """File of exactly 2 clusters: read, rewrite byte by byte, read back."""
    im = Image(spc)
    size = 2 * im.cbytes
    data = pattern(size, 5, 1)
    im.add_file("al", im.root, "aligned.bin", "ALIGNED", "BIN", data, fragmented=True)
    newdata = pattern(size, 7, 3)
    p = Prog()
    p.mount()
    p.fopen(0, "/aligned.bin")
    p.fread(0, 0xFFFFFFFF, data, EOF)
    p.fread(0, 10, b"", EOF)
    p.fdh(0, access=size, owner=1)
    p.fseek(0, 0)
    p.fread(0, 0xFFFFFFFF, data, EOF)
    p.fseek(0, 0)
    p.fwrite(0, size, 7, 3, size, 0)
    p.fwrite(0, 1, 1, 1, 0, EOF)
    p.fclose(0)
    p.fopen(1, "/aligned.bin")
    p.fread(1, 0xFFFFFFFF, newdata, EOF)
    return im, p, im.file_lbas("al"), [("al", newdata)]


def case_s7b(spc):
    """Seek to exactly the end of files whose size is a multiple of the
    cluster size, then read and write (end of file), then seek back."""
    im = Image(spc)
    size = 2 * im.cbytes
    data = pattern(size, 5, 1)
    im.add_file("al", im.root, "aligned.bin", "ALIGNED", "BIN", data)
    d1 = pattern(im.cbytes, 9, 2)
    im.add_file("a1", im.root, "one_cluster.bin", "ONECLUS", "BIN", d1)
    p = Prog()
    p.mount()
    p.fopen(0, "/aligned.bin")
    p.fseek(0, size)
    p.fdh(0, access=size, sector=spc - 1, index=SECTOR, owner=0)
    p.fread(0, 10, b"", EOF)
    p.fwrite(0, 1, 1, 1, 0, EOF)
    p.fseek(0, size)
    p.fseek(0, size - 1)
    p.fread(0, 10, data[-1:], EOF)
    p.fseek(0, 0)
    p.fread(0, 0xFFFFFFFF, data, EOF)
    p.fopen(1, "/one_cluster.bin")
    p.fseek(1, len(d1))
    p.fread(1, 5, b"", EOF)
    p.fseek(1, 0)
    p.fread(1, 0xFFFFFFFF, d1, EOF)
    p.fclose(0)
    p.fclose(1)
    return im, p, set(), []


def case_s8a(spc):
    """File whose size is larger than its chain of 2 clusters (corrupt file
    system): reading behind the end of the chain is FAT32$ERR_ILLEGAL_CLUS."""
    im = Image(spc)
    chain_bytes = 2 * im.cbytes
    data = pattern(chain_bytes, 3, 5)
    im.add_file("co", im.root, "corrupt.bin", "CORRUPT", "BIN", data, nclus=2,
                size=chain_bytes + 1000)
    p = Prog()
    p.mount()
    p.fopen(0, "/corrupt.bin")
    p.fread(0, 0xFFFFFFFF, data, ERR_ILLEGAL_CLUS)
    p.fread(0, 10, b"", ERR_ILLEGAL_CLUS)
    p.fread(0, 10, b"", ERR_ILLEGAL_CLUS)
    p.fseek(0, 0)
    p.fread(0, 0xFFFFFFFF, data, ERR_ILLEGAL_CLUS)
    return im, p, set(), []


def case_s8b(spc):
    """File whose size is larger than its chain of 2 clusters: writing behind
    the end of the chain is FAT32$ERR_ILLEGAL_CLUS, nothing else is written."""
    im = Image(spc)
    chain_bytes = 2 * im.cbytes
    data = pattern(chain_bytes, 3, 5)
    im.add_file("co", im.root, "corrupt.bin", "CORRUPT", "BIN", data, nclus=2,
                size=chain_bytes + 1000)
    p = Prog()
    p.mount()
    p.fopen(0, "/corrupt.bin")
    p.fwrite(0, chain_bytes + 1000, 1, 0, chain_bytes, ERR_ILLEGAL_CLUS)
    p.fwrite(0, 1, 1, 0, 0, ERR_ILLEGAL_CLUS)
    p.fwrite(0, 1, 1, 0, 0, ERR_ILLEGAL_CLUS)
    p.fclose(0)
    return im, p, im.file_lbas("co"), [("co", pattern(chain_bytes, 1, 0))]


def case_s8c(spc):
    """File whose size is larger than its chain of 2 clusters: seeking to
    exactly the end of the chain is allowed (a read or a write there is
    FAT32$ERR_ILLEGAL_CLUS), seeking behind it is FAT32$ERR_ILLEGAL_CLUS."""
    im = Image(spc)
    chain_bytes = 2 * im.cbytes
    data = pattern(chain_bytes, 3, 5)
    im.add_file("co", im.root, "corrupt.bin", "CORRUPT", "BIN", data, nclus=2,
                size=chain_bytes + 1000)
    p = Prog()
    p.mount()
    p.fopen(0, "/corrupt.bin")
    p.fseek(0, chain_bytes)
    p.fdh(0, access=chain_bytes, sector=spc - 1, index=SECTOR, owner=0)
    p.fread(0, 10, b"", ERR_ILLEGAL_CLUS)
    p.fread(0, 10, b"", ERR_ILLEGAL_CLUS)
    p.fwrite(0, 1, 1, 0, 0, ERR_ILLEGAL_CLUS)
    p.fseek(0, chain_bytes + 1, ERR_ILLEGAL_CLUS)
    p.fseek(0, chain_bytes + SECTOR, ERR_ILLEGAL_CLUS)
    p.fseek(0, chain_bytes + 1000, ERR_ILLEGAL_CLUS)
    p.fseek(0, chain_bytes + 1000, ERR_ILLEGAL_CLUS)
    p.fseek(0, chain_bytes - 1)
    p.fread(0, 10, data[-1:], ERR_ILLEGAL_CLUS)
    p.fseek(0, 0)
    p.fread(0, 0xFFFFFFFF, data, ERR_ILLEGAL_CLUS)
    return im, p, set(), []


def _s9_image(spc):
    im = Image(spc)
    d3 = im.add_dir(im.root, "full_three", "FULL3", 3)
    d3.fill_long(0, prefix="three", width=1)
    wdata = pattern(3000, 0, 0x55)
    im.add_file("w", im.root, "w.bin", "W", "BIN", wdata)
    size = 2 * im.cbytes
    im.add_file("al", im.root, "aligned.bin", "ALIGNED", "BIN", pattern(size, 5, 1))
    return im, d3, wdata, size


def _wexp(wdata, n, step, seed):
    return pattern(n, step, seed) + wdata[n:]


def case_s9a(spc):
    """Dirty file, listing of a full directory to its end, continue writing."""
    im, d3, wdata, _ = _s9_image(spc)
    p = Prog()
    p.mount()
    p.fopen(1, "/w.bin")
    p.fwrite(1, 100, 3, 1, 100, 0)
    p.cd("/full_three")
    p.od(0)
    p.ls(0, d3.expect)
    p.fwrite(1, 900, 3, (1 + 100 * 3) & 0xFF, 900, 0)
    p.fclose(1)
    exp = _wexp(wdata, 1000, 3, 1)
    p.fopen(2, "/w.bin")
    p.fread(2, 0xFFFFFFFF, exp, EOF)
    return im, p, im.file_lbas("w"), [("w", exp)]


def case_s9b(spc):
    """Listing of a full directory to its end, then open and write a file."""
    im, d3, wdata, _ = _s9_image(spc)
    p = Prog()
    p.mount()
    p.cd("/full_three")
    p.od(0)
    p.ls(0, d3.expect, extra=0)
    p.fopen(1, "/w.bin")
    p.fwrite(1, 1000, 3, 1, 1000, 0)
    p.fclose(1)
    exp = _wexp(wdata, 1000, 3, 1)
    p.fopen(2, "/w.bin")
    p.fread(2, 0xFFFFFFFF, exp, EOF)
    return im, p, im.file_lbas("w"), [("w", exp)]


def case_s9c(spc):
    """Dirty file, listing to the end, writing again without another call."""
    im, d3, wdata, _ = _s9_image(spc)
    p = Prog()
    p.mount()
    p.cd("/full_three")
    p.fopen(1, "/w.bin")
    p.fwrite(1, 100, 3, 1, 100, 0)
    p.od(0)
    p.ls(0, d3.expect, extra=0)
    p.fwrite(1, 900, 3, (1 + 100 * 3) & 0xFF, 900, 0)
    p.fclose(1)
    exp = _wexp(wdata, 1000, 3, 1)
    p.fopen(2, "/w.bin")
    p.fread(2, 0xFFFFFFFF, exp, EOF)
    return im, p, im.file_lbas("w"), [("w", exp)]


def case_s9d(spc):
    """A directory handle at its end is called again while a dirty file owns
    the sector buffer."""
    im, d3, wdata, _ = _s9_image(spc)
    p = Prog()
    p.mount()
    p.cd("/full_three")
    p.od(0)
    p.ls(0, d3.expect, extra=0)
    p.fopen(1, "/w.bin")
    p.fwrite(1, 100, 3, 1, 100, 0)
    p.ls(0, [], extra=2)
    p.fwrite(1, 900, 3, (1 + 100 * 3) & 0xFF, 900, 0)
    p.ls(0, [], extra=1)
    p.fclose(1)
    exp = _wexp(wdata, 1000, 3, 1)
    p.fopen(2, "/w.bin")
    p.fread(2, 0xFFFFFFFF, exp, EOF)
    return im, p, im.file_lbas("w"), [("w", exp)]


def case_s9e(spc):
    """Dirty file, seek of another file to its end (multiple of the cluster
    size), continue writing."""
    im, d3, wdata, size = _s9_image(spc)
    p = Prog()
    p.mount()
    p.fopen(1, "/w.bin")
    p.fwrite(1, 100, 3, 1, 100, 0)
    p.fopen(2, "/aligned.bin")
    p.fseek(2, size)
    p.fwrite(1, 900, 3, (1 + 100 * 3) & 0xFF, 900, 0)
    p.fread(2, 3, b"", EOF)
    p.fclose(1)
    p.fclose(2)
    exp = _wexp(wdata, 1000, 3, 1)
    p.fopen(3, "/w.bin")
    p.fread(3, 0xFFFFFFFF, exp, EOF)
    return im, p, im.file_lbas("w"), [("w", exp)]


def case_s12(spc):
    """Broken sequences of long-name records: the entry is listed with its
    short name, the following entries are listed, the stack stays intact."""
    im = Image(spc)
    d = im.add_dir(im.root, "broken_lfn", "BROKEN", 2)
    # 2 records, the second one with a wrong record number
    s11 = sfn_bytes("ORPH", "BIN")
    recs = lfn_entries("orphan_long_file_name_x", s11)
    bad = bytearray(recs[1])
    bad[0] = 0x05
    d.add_raw(recs[0])
    d.add_raw(bytes(bad))
    d.add_raw(dirent(s11, 0x20, 0, 0), ("ORPH.BIN", 0))
    d.add_entry("normal_after_one.bin", "NORMAL1", "BIN", 0x20, 0, 0)
    # 3 records, the last one with a wrong checksum
    s11 = sfn_bytes("CHKS", "BIN")
    recs = lfn_entries("checksum_broken_long_name_y", s11)
    assert len(recs) == 3
    bad = bytearray(recs[2])
    bad[13] ^= 0x5A
    d.add_raw(recs[0])
    d.add_raw(recs[1])
    d.add_raw(bytes(bad))
    d.add_raw(dirent(s11, 0x20, 0, 0), ("CHKS.BIN", 0))
    d.add_entry("normal_after_two.bin", "NORMAL2", "BIN", 0x20, 0, 0)
    # 3 records, interrupted by a deleted record after the second one
    s11 = sfn_bytes("DELI", "BIN")
    recs = lfn_entries("deleted_in_between_the_long_name_z", s11)
    assert len(recs) == 3
    d.add_raw(recs[0])
    d.add_raw(recs[1])
    d.add_raw(b"\xE5" + dirent(sfn_bytes("GONE", "BIN"), 0x20, 0, 0)[1:])
    for r in recs[2:]:
        d.add_raw(r)
    d.add_raw(dirent(s11, 0x20, 0, 0), ("DELI.BIN", 0))
    d.add_entry("normal_after_three.bin", "NORMAL3", "BIN", 0x20, 0, 0)
    p = Prog()
    p.mount()
    p.cd("/broken_lfn")
    p.od(0)
    p.ls(0, d.expect, extra=1)
    return im, p, set(), []


def case_s13(spc):
    """FAT entries that cannot be part of a chain (0, 1, bad cluster) after
    the first cluster of a directory and of a file: the error is
    FAT32$ERR_ILLEGAL_CLUS, and every further call returns it again."""
    im = Image(spc)
    dirs = []
    for nm, sn, link in (("ill_zero", "ILL0", 0x00000000), ("ill_one", "ILL1", 0x00000001),
                         ("ill_bad", "ILLBAD", 0x0FFFFFF7), ("ill_badm", "ILLBADM", 0xFFFFFFF7)):
        d = im.add_dir(im.root, nm, sn, 2, last_link=link)
        d.fill_long(d.capacity - im.spc * 16, prefix=nm, width=1)
        assert d.free() == im.spc * 16
        dirs.append(("/" + nm, d))
    files = []
    for key, link in (("f0", 0x00000000), ("f1", 0x00000001), ("f7", 0x0FFFFFF7)):
        data = pattern(3 * im.cbytes, 7, len(files) + 1)
        im.add_file(key, im.root, "ill_%s.bin" % key, "ILL" + key.upper(), "BIN", data,
                    nclus=3, last_link=link)
        files.append((key, data))
    p = Prog()
    p.mount()
    for path, d in dirs:
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect, end=ERR_ILLEGAL_CLUS)
        p.fdh(0, sector=spc - 1, index=SECTOR, owner=0)
    for n, (key, data) in enumerate(files):
        p.fopen(n, "/ill_%s.bin" % key)
        p.fread(n, 0xFFFFFFFF, data[:2 * im.cbytes], ERR_ILLEGAL_CLUS)
        p.fread(n, 10, b"", ERR_ILLEGAL_CLUS)
        p.fseek(n, 3 * im.cbytes, ERR_ILLEGAL_CLUS)
        p.fseek(n, 0)
        p.fread(n, 10, data[:10], 0)
    return im, p, set(), []


def case_s14(spc):
    """Long-name records without their short entry in the last records of a
    full directory: the end of the chain ends the directory."""
    im = Image(spc)
    dirs = []
    for nm, sn, width in (("lfn_end_one", "LFNEND1", 1), ("lfn_end_two", "LFNEND2", 2)):
        d = im.add_dir(im.root, nm, sn, 2)
        d.fill_long(width, prefix=nm, width=1)
        s11 = sfn_bytes("MISSING", "BIN")
        name = ("no_short_entry_after_this_" * 2)[:13 * width - 1]
        for r in lfn_entries(name, s11):
            d.add_raw(r)
        assert d.free() == 0
        dirs.append(("/" + nm, d))
    p = Prog()
    p.mount()
    for path, d in dirs:
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect)
    return im, p, set(), []


def _lfn(longname, sname):
    s11 = sfn_bytes(sname, "BIN")
    return s11, lfn_entries(longname, s11)


def case_s15(spc):
    """Long names whose last records (the ones in front of the short entry)
    are missing: the file is listed with its short name and the next file is
    listed normally; in front of the start of another long name, the next
    file keeps its long name."""
    im = Image(spc)
    d = im.add_dir(im.root, "lfn_short", "LFNSHORT", 2)
    # 3 records, record 1 is missing
    s11, recs = _lfn("missing_record_one_of_three_x", "MISS1")
    assert len(recs) == 3
    for r in recs[:2]:
        d.add_raw(r)
    d.add_raw(dirent(s11, 0x20, 0, 11), ("MISS1.BIN", 11))
    d.add_entry("next_after_miss1.bin", "NEXT1", "BIN", 0x20, 0, 12)
    # 3 records, records 2 and 1 are missing
    s11, recs = _lfn("missing_records_two_and_one_y", "MISS2")
    assert len(recs) == 3
    d.add_raw(recs[0])
    d.add_raw(dirent(s11, 0x20, 0, 13), ("MISS2.BIN", 13))
    d.add_entry(None, "NEXT2", "BIN", 0x20, 0, 14)
    # 3 records without record 1 and without a short entry, then a file with
    # a long name of 3 records (the record counter does not match)
    s11, recs = _lfn("orphan_without_short_entry_z", "ORPH3")
    assert len(recs) == 3
    for r in recs[:2]:
        d.add_raw(r)
    d.add_entry("keeps_its_long_name_three.bin", "KEEPS3", "BIN", 0x20, 0, 15)
    # the same, followed by a long name of 1 record (the record counter
    # matches, the checksum does not)
    s11, recs = _lfn("another_orphan_without_short", "ORPH4")
    assert len(recs) == 3
    for r in recs[:2]:
        d.add_raw(r)
    d.add_entry("keeps_one.bin", "KEEPS1", "BIN", 0x20, 0, 16)
    d.add_entry("last_file_here.bin", "LASTF", "BIN", 0x20, 0, 17)
    p = Prog()
    p.mount()
    p.cd("/lfn_short")
    p.od(0)
    p.ls(0, d.expect, extra=1)
    return im, p, set(), []


def _lfn_rec_05(chk=0x77):
    """A long-name record whose first byte is 0x05."""
    b = bytearray(32)
    b[0] = 0x05
    for i in range(5):
        struct.pack_into("<H", b, 1 + 2 * i, ord("a") + i)
    b[11] = 0x0F
    b[13] = chk
    for i in range(6):
        struct.pack_into("<H", b, 14 + 2 * i, 0xFFFF)
    for i in range(2):
        struct.pack_into("<H", b, 28 + 2 * i, 0xFFFF)
    return bytes(b)


def case_s16(spc):
    """Orphan long-name records with the first byte 0x05: they are skipped
    (no endless loop), alone in a directory and right in front of files."""
    im = Image(spc)
    da = im.add_dir(im.root, "orphan05_alone", "ORPH05A", 1)
    da.add_raw(_lfn_rec_05())
    db = im.add_dir(im.root, "orphan05_before", "ORPH05B", 1)
    db.add_raw(_lfn_rec_05())
    db.add_entry("valid_after_orphan.bin", "VALID", "BIN", 0x20, 0, 21)
    db.add_raw(_lfn_rec_05(0x12))
    db.add_entry(None, "SHORTAF", "BIN", 0x20, 0, 22)
    db.add_raw(_lfn_rec_05())
    db.add_raw(_lfn_rec_05())
    db.add_entry("after_two_orphans.bin", "AFTER2", "BIN", 0x20, 0, 23)
    p = Prog()
    p.mount()
    for path, d in (("/orphan05_alone", da), ("/orphan05_before", db)):
        p.cd(path)
        p.od(0)
        p.ls(0, d.expect, extra=2)
    return im, p, set(), []


def case_s17(spc):
    """Valid long names of 6, 7 and 20 records: record 5 starts with 0x05
    inside the sequence."""
    im = Image(spc)
    d = im.add_dir(im.root, "long_names", "LONGNAME", 3)
    for n, (length, sname) in enumerate(((70, "SIX"), (80, "SEVEN"), (255, "TWENTY"))):
        name = (("record_five_starts_with_0x05_%d_" % n) * 12)[:length]
        s11, recs = _lfn(name, sname)
        assert len(recs) == -(-length // 13) and recs[-5][0] == 0x05
        d.add_entry(name, sname, "BIN", 0x20, 0, 30 + n)
        d.add_entry(None, "SHORT%d" % n, "BIN", 0x20, 0, 40 + n)
    p = Prog()
    p.mount()
    p.cd("/long_names")
    p.od(0)
    p.ls(0, d.expect, extra=1)
    return im, p, set(), []


CASES = {
    "S1": case_s1, "S1t": case_s1t, "S2": case_s2, "S3": case_s3, "S4": case_s4,
    "S5": case_s5, "S6": case_s6, "S7a": case_s7a, "S7b": case_s7b,
    "S8a": case_s8a, "S8b": case_s8b, "S8c": case_s8c,
    "S9a": case_s9a, "S9b": case_s9b, "S9c": case_s9c, "S9d": case_s9d, "S9e": case_s9e,
    "S12": case_s12, "S13": case_s13, "S14": case_s14,
    "S15": case_s15, "S16": case_s16, "S17": case_s17,
}


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def run_case(job):
    name, spc, b, work, keep = job
    d = os.path.join(work, "%s_%d" % (name, spc))
    os.makedirs(d, exist_ok=True)
    try:
        im, prog, writable, host = CASES[name](spc)
        img = os.path.join(d, "card.img")
        im.write(img)
        with open(os.path.join(d, "t_src.asm"), "w") as f:
            f.write(prog.asm(b))
        preprocess(os.path.join(d, "t_src.asm"), os.path.join(d, "t.asm"))
        r = subprocess.run([b["qasm"], "t.asm", "t.out"], cwd=d, capture_output=True,
                           text=True, timeout=120)
        if r.returncode != 0 or not os.path.exists(os.path.join(d, "t.out")):
            return name, spc, ["testbed assembly failed: " + (r.stdout + r.stderr)[-500:]]
        log = os.path.join(d, "sd.log")
        env = dict(os.environ, QNICE_SD_LOG=log)
        try:
            e = subprocess.run([b["emu"], "-a", img, "-b", "0x8000", b["monitor"],
                                os.path.join(d, "t.out")], stdin=subprocess.DEVNULL,
                               capture_output=True, env=env, timeout=EMU_TIMEOUT)
            text = e.stdout.decode("latin-1")
            timeout = False
        except subprocess.TimeoutExpired as ex:
            text = (ex.stdout or b"").decode("latin-1")
            text += "\n<timeout>\n"
            timeout = True
        with open(os.path.join(d, "output.txt"), "w") as f:
            f.write(text)
        acc = []
        if os.path.exists(log):
            for line in open(log):
                op, lba = line.split()
                acc.append((op, int(lba, 16)))
        dev = judge(prog, parse(text))
        if timeout:
            dev.insert(0, "no end within %d s (endless loop?)" % EMU_TIMEOUT)
        dev += judge_access(im, acc, writable)
        for key, exp in host:
            got = im.read_file(img, key, len(exp))
            if got != exp:
                k = next(i for i in range(len(exp)) if got[i] != exp[i])
                dev.append("file %s on the image differs from byte %d on" % (key, k))
        if not keep:
            os.remove(img)
        return name, spc, dev
    except Exception as ex:            # a broken case must not stop the others
        return name, spc, ["exception: %r" % ex]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--spc", default="1,8,16,32,64")
    ap.add_argument("--case", default=",".join(CASES))
    ap.add_argument("--fat32", default=None)
    ap.add_argument("--keep", default=None)
    a = ap.parse_args()
    names = a.case.split(",")
    for n in names:
        if n not in CASES:
            print("unknown case %s; cases: %s" % (n, " ".join(CASES)))
            return 2
    spcs = [int(x) for x in a.spc.split(",")]
    fat32 = os.path.abspath(a.fat32) if a.fat32 else None

    tmp = tempfile.mkdtemp(prefix="qnice-fat32-chain-")
    work = os.path.abspath(a.keep) if a.keep else tmp
    os.makedirs(work, exist_ok=True)
    try:
        b = build(tmp, fat32)
        jobs = [(n, s, b, work, bool(a.keep)) for n in names for s in spcs]
        failures = []
        with Pool(max(1, a.jobs)) as pool:
            for name, spc, dev in pool.imap(run_case, jobs):
                if dev:
                    failures.append((name, spc, dev))
                    print("FAIL %-4s spc=%-2d %s" % (name, spc, dev[0]), flush=True)
                    for line in dev[1:4]:
                        print("                 %s" % line, flush=True)
                else:
                    print("PASS %-4s spc=%-2d" % (name, spc), flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print("FAT32 CHAIN TEST FAILED: %d of %d cases: %s" % (
            len(failures), len(jobs), " ".join("%s/%d" % (n, s) for n, s, _ in failures)))
        return 1
    print("FAT32 CHAIN TEST OK: %d cases" % len(jobs))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("FAIL: %s" % error)
        if isinstance(error, subprocess.CalledProcessError):
            print((error.stdout or "") + (error.stderr or ""))
        sys.exit(1)
