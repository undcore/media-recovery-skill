"""Read bounded file metadata from a covered offline volume. All offsets are bytes."""
from dataclasses import dataclass
import struct

from device import guard, Stop
from ntfs_streams import Packed, resolve_list, stream

LIMIT = 1_000_000


@dataclass
class Entry:
    name: str
    size: int
    runs: list
    inline: bytes | None = None
    deleted: bool = False
    metadata_only: bool = False
    record_number: int | None = None


def u(buf, pos, n=4):
    guard(0 <= pos <= len(buf)-n, "short_field")
    return int.from_bytes(buf[pos:pos+n], "little")


def component(name):
    guard(name and name not in (".", "..") and not any(x in name for x in "\\/:\x00"),
          "invalid_name")
    return name


def subset(runs, pos, n):
    """Translate logical bytes through runs in logical order (including backward seeks)."""
    for a, size in runs:
        if not n:
            return
        if pos < size:
            take = min(size-pos, n)
            yield a+pos, take
            n -= take
        pos = max(0, pos-size)
    guard(n == 0, "short_chain")


class Volume:
    def __init__(self, image, offset, size):
        guard(0 <= offset < offset+size <= image.size, "partition_bounds")
        self.image, self.offset, self.size = image, offset, size
        self.fallbacks = []
        self.resident = {}
        try:
            self.boot = self.read(0, 512)
            guard(self.boot[510:] == b"\x55\xaa", "boot_signature")
            if self.boot[3:11] == b"NTFS    ":
                guard(self.valid_ntfs(self.boot), "boot_geometry")
        except Stop:
            candidates = []
            for sector in (512, 4096):
                if size <= sector:
                    continue
                try:
                    backup = self.read(size-sector, 512)
                except Stop:
                    continue
                if self.valid_ntfs(backup) and u(backup,11,2) == sector and (
                        u(backup,40,8)+1)*sector == size:
                    candidates.append(backup)
            if len(candidates) != 1:
                raise
            self.boot = candidates[0]
            self.fallbacks.append("ntfs_backup_boot")
        self.skipped = 0

    def valid_ntfs(self, b):
        sector = u(b,11,2)
        total = u(b,40,8)
        return (b[3:11] == b"NTFS    " and b[510:] == b"\x55\xaa" and
                sector in (512,4096) and b[13] and not b[13] & (b[13]-1) and
                0 < total*sector <= self.size and u(b,48,8) != u(b,56,8) and
                all(0 < u(b,i,8)*b[13] < total for i in (48,56)))

    def read(self, pos, size):
        guard(0 <= pos <= pos+size <= self.size, "volume_bounds")
        return self.image.read(self.offset+pos, size)

    def scan(self):
        b = self.boot
        if b[3:11] == b"NTFS    ":
            self.fs = "NTFS"
            entries = self.ntfs()
        else:
            entries = self.fat(b[3:11] == b"EXFAT   ")
        for item in entries:
            item.runs = [((p.absolute(self.offset) if isinstance(p, Packed) else
                           None if p is None else self.offset+p), n) for p, n in item.runs]
        return entries

    def runlist(self, attr):
        return stream([attr], self.cluster, self.size)

    @staticmethod
    def value(attr):
        start, n = u(attr, 20, 2), u(attr, 16)
        guard(24 <= start <= start+n <= len(attr), "resident_bounds")
        return bytes(attr[start:start+n])

    def mft_raw(self, index):
        n = self.record_size
        guard(0 <= index < self.records, "mft_bounds")
        return b"".join(self.read(p, count) for p,count in subset(self.layout, index*n, n))

    def attributes(self, raw, number, base=0):
        buf = bytearray(raw)
        guard(buf[:4] == b"FILE", "not_file")
        usa, count = u(buf, 4, 2), u(buf, 6, 2)
        guard(count == len(buf)//512+1 and 42 <= usa <= 510-2*count, "bad_fixup")
        for j in range(1, count):
            end = j*512
            guard(buf[end-2:end] == buf[usa:usa+2], "torn_record")
            buf[end-2:end] = buf[usa+j*2:usa+j*2+2]
        guard(u(buf, 32, 8) == base and (usa < 48 or u(buf, 44) == number), "extension_record")
        i, end = u(buf, 20, 2), u(buf, 24)
        guard(usa+2*count <= i < end <= len(buf), "bad_record")
        attrs = []
        while u(buf, i) != 0xffffffff:
            size = u(buf, i+4)
            guard(size >= 24 and i+size <= end and buf[i+8] in (0, 1), "bad_attribute")
            attrs.append(bytes(buf[i:i+size]))
            i += size
        return u(buf, 16, 2), u(buf, 22, 2), attrs

    def record(self, raw, number):
        seq, flags, attrs = self.attributes(raw, number)
        lists = [a for a in attrs if u(a,0) == 0x20]
        guard(all(u(a,0) != 0xc0 for a in attrs), "reparse_point")
        if lists:
            guard(len(lists) == 1 and flags & 1, "ambiguous_list")
            attrs = resolve_list(self, lists[0], number, seq, attrs)
        names, chunks, data = [], [], None
        for a in attrs:
            if a[9]:
                continue
            if u(a,0) == 0x30:
                guard(not a[8], "filename_layout")
                value = self.value(a)
                guard(len(value) >= 66 and 66+value[64]*2 <= len(value), "invalid_filename")
                if value[65] != 2:
                    name = value[66:66+2*value[64]].decode("utf-16le")
                    names.append((u(value, 0, 6), u(value, 6, 2), name))
            elif u(a,0) == 0x80:
                chunks.append(a)
        if chunks:
            first = chunks[0]
            if not first[8]:
                guard(len(chunks) == 1 and not u(first,12,2), "resident_flags")
                value = self.value(first)
                data = (len(value), [], value)
                if value and number and flags & 1 and not lists:
                    # Attribute offsets refer to the fixed-up record. The two original
                    # bytes at each sector trailer are stored in the update sequence array.
                    start = u(raw,20,2)+sum(map(len,attrs[:attrs.index(first)]))+u(first,20,2)
                    self.resident[number] = (start,len(value),u(raw,4,2))
            else:
                try:
                    if number == 0:
                        guard(not u(first,12,2), "special_mft")
                    data = stream(chunks, self.cluster, self.size)
                except Stop:
                    if flags & 1:
                        raise
                    data = (None, [], None)
        return seq, flags, names, data

    def bootstrap(self, source, primary, record):
        _, flags, names, mft = self.record(self.read(source, record), 0)
        guard(flags & 1 and any(n == "$MFT" for _,_,n in names) and mft and mft[1]
              and mft[1][0][0] == primary, "mft_missing")
        length, layout, _ = mft
        guard(length % record == 0 and 6 <= length//record <= LIMIT, "mft_limit")
        return length, layout

    def ntfs(self):
        b = self.boot
        sector = u(b, 11, 2)
        self.cluster = sector*b[13]
        exponent = struct.unpack_from("b", b, 64)[0]
        record = 1 << -exponent if exponent < 0 else exponent*self.cluster
        guard(sector in (512, 4096) and b[13] and not b[13] & (b[13]-1)
              and record in (1024, 2048, 4096) and
              0 < u(b, 40, 8)*sector <= self.size, "ntfs_geometry")
        self.size = u(b, 40, 8)*sector
        first = u(b, 48, 8)*self.cluster
        try:
            length, layout = self.bootstrap(first, first, record)
        except (Stop, UnicodeError):
            mirror = u(b, 56, 8)*self.cluster
            length, layout = self.bootstrap(mirror, first, record)
            self.fallbacks.append("ntfs_mft_mirror")
        self.layout, self.record_size, self.records = layout, record, length//record
        dirs, files = {}, []
        for index in range(5, length//record):
            if 6 <= index < 16:
                continue
            try:
                raw = self.mft_raw(index)
                if raw[:4] == bytes(4):
                    continue
                seq, flags, names, data = self.record(raw, index)
                if flags & 2:
                    if flags & 1 and names:
                        dirs[index] = (seq, names[0])
                elif data is not None or not flags & 1:
                    for ref in names:
                        files.append((ref, data or (None, [], None), not flags & 1, index))
            except (Stop, UnicodeError):
                self.skipped += 1
        guard(5 in dirs, "missing_root")
        result = []
        for (parent, version, name), data, deleted, index in files:
            try:
                parts = [component(name)]
                while True:
                    guard(parent in dirs and version == dirs[parent][0] and len(parts) <= 128,
                          "orphan_or_cycle")
                    if parent == 5:
                        break
                    parent, version, label = dirs[parent][1]
                    parts.append(component(label))
                result.append(Entry("/".join(reversed(parts)), *data, deleted, data[0] is None, index))
            except Stop:
                self.skipped += 1
        return result

    def fat(self, ex):
        b = self.boot
        if ex:
            guard(b[108] in (9, 12) and b[109] <= 25-b[108] and b[110] == 1,
                  "exfat_geometry")
            sector, spc = 1 << b[108], 1 << b[109]
            total, start, length = u(b, 72, 8), u(b, 80), u(b, 84)
            heap, count, root = u(b, 88), u(b, 92), u(b, 96)
            width = 4
            self.fs = "exFAT"
        else:
            sector, spc, start = u(b, 11, 2), b[13], u(b, 14, 2)
            guard(sector in (512, 1024, 2048, 4096) and spc and not spc & (spc-1)
                  and b[16] in (1, 2), "fat_geometry")
            total = u(b, 19, 2) or u(b, 32)
            length = u(b, 22, 2) or u(b, 36)
            fixed = u(b, 17, 2)*32
            root_pos = (start+length*b[16])*sector
            heap = (root_pos+fixed+sector-1)//sector
            count = (total-heap)//spc
            guard(count >= 4085, "fat12_unsupported")
            width = 2 if count < 65525 else 4
            guard(bool(fixed) == (width == 2), "fat_type")
            root = None if fixed else u(b, 44)
            self.fs = "FAT16" if fixed else "FAT32"
        guard(0 < start < start+length <= heap and 0 < count and
              (count+2)*width <= length*sector and heap+count*spc <= total and
              total*sector <= self.size, "fat_bounds")
        cluster = sector*spc
        mask = 0xffffffff if ex else (0xffff if width == 2 else 0x0fffffff)
        eoc = mask if ex else mask-7
        cache = {}

        def link(c):
            page, offset = divmod(c*width, sector)
            if page not in cache:
                if len(cache) == 4096:
                    cache.clear()
                cache[page] = self.read((start+page)*sector, sector)
            return u(cache[page], offset, width) & mask

        def chain(c, size, contiguous):
            guard(2 <= c <= count+1, "bad_cluster")
            if contiguous:
                guard(size and size <= (count+2-c)*cluster, "bad_extent")
                return [(heap*sector+(c-2)*cluster, size)]
            runs, visited = [], set()
            while c < eoc:
                guard(2 <= c <= count+1 and c not in visited and len(visited) < LIMIT,
                      "bad_chain")
                visited.add(c)
                pos = heap*sector+(c-2)*cluster
                if runs and sum(runs[-1]) == pos:
                    runs[-1] = (runs[-1][0], runs[-1][1]+cluster)
                else:
                    runs.append((pos, cluster))
                c = link(c)
            if size is not None:
                guard((len(visited)-1)*cluster < size <= len(visited)*cluster, "chain_length")
                return list(subset(runs, 0, size))
            return runs

        pending, seen, result = [("", root, None, False)], set(), []
        entries = 0
        while pending:
            prefix, first, size, contiguous = pending.pop()
            try:
                guard(first not in seen and len(seen) < LIMIT and prefix.count("/") < 128,
                      "directory_cycle")
                seen.add(first)
                runs = chain(first, size, contiguous) if first is not None else [(root_pos, fixed)]
                guard(sum(n for _, n in runs) <= 32 << 20, "directory_limit")
                buf = b"".join(self.read(a, n) for a, n in runs)
                for name, directory, c, n, flat in directory_entries(buf, ex):
                    entries += 1
                    guard(entries <= LIMIT, "directory_limit")
                    name = prefix + component(name)
                    if directory:
                        pending.append((name+"/", c, n if ex else None, flat))
                    else:
                        try:
                            result.append(Entry(name, n, chain(c, n, flat) if n else []))
                        except Stop:
                            self.skipped += 1
            except (Stop, UnicodeError):
                if not prefix:
                    raise
                self.skipped += 1
        return result


def rotate(data, bits):
    value = 0
    for byte in data:
        value = (((value >> 1) | ((value & 1) << (bits-1))) + byte) & ((1 << bits)-1)
    return value


def directory_entries(buf, ex):
    i, lfn = 0, []
    while i+32 <= len(buf) and buf[i]:
        row, i = buf[i:i+32], i+32
        if ex:
            if row[0] != 0x85:
                continue
            n = row[1]*32
            group, i = buf[i:i+n], i+n
            guard(len(group) == n and n >= 64 and group[0] == 0xc0 and
                  rotate(row[:2]+row[4:]+group, 16) == u(row, 2, 2), "bad_exfat_entry")
            guard(group[3] and 32+((group[3]+14)//15)*32 == n and
                  all(group[j] == 0xc1 for j in range(32, n, 32)), "name_length")
            name = b"".join(group[j+2:j+32] for j in range(32, n, 32))
            size = u(group, 24, 8)
            guard(u(group, 8, 8) == size, "uninitialized_data")
            yield (name[:group[3]*2].decode("utf-16le"), bool(row[4] & 16), u(group, 20),
                   size, bool(group[1] & 2))
            continue
        if row[0] == 0xe5:
            lfn.clear()
        elif row[11] == 0x0f:
            guard(len(lfn) < 20, "long_name_limit")
            lfn.append(row)
        else:
            if not row[11] & 8 and row[0] != 46:
                if lfn:
                    chunks = []
                    for j, part in enumerate(reversed(lfn), 1):
                        guard(part[0] == (j | (64 if j == len(lfn) else 0)) and
                              part[13] == rotate(row[:11], 8), "bad_long_name")
                        chunks.append(part[1:11]+part[14:26]+part[28:32])
                    name = b"".join(chunks).decode("utf-16le").split("\0")[0]
                else:
                    stem, ext = row[:8].rstrip().decode("cp437"), row[8:11].rstrip().decode("cp437")
                    name = (stem.lower() if row[12] & 8 else stem)
                    if ext:
                        name += "."+(ext.lower() if row[12] & 16 else ext)
                yield name, bool(row[11] & 16), (u(row, 20, 2) << 16)+u(row, 26, 2), u(row, 28), False
            lfn.clear()
