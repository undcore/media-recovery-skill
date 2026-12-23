"""Bounded NTFS data attributes. Offsets stay volume-relative until catalog export."""
from dataclasses import dataclass

from device import guard


def field(buf, offset, n):
    guard(0 <= offset <= len(buf)-n, "short_attribute")
    return int.from_bytes(buf[offset:offset+n], "little")


@dataclass(frozen=True)
class Packed:
    parts: tuple

    def absolute(self, offset):
        return Packed(tuple((p+offset, n) for p,n in self.parts))


def decompress(src, needed):
    """Decode complete LZNT1 chunks with a fresh dictionary every 4096 bytes."""
    guard(0 < needed <= 65536 and len(src) <= 65536, "compression_bounds")
    result, i = bytearray(), 0
    while len(result) < needed:
        header = field(src, i, 2)
        guard(header & 0x7000 == 0x3000, "compression_header")
        i += 2
        end = i+(header & 4095)+1
        guard(end <= len(src), "truncated_chunk")
        if not header & 0x8000:
            chunk = src[i:end]
            i = end
        else:
            chunk = bytearray()
            while i < end:
                flags = src[i]
                i += 1
                for bit in range(8):
                    if i == end:
                        break
                    if flags & (1 << bit):
                        guard(i+2 <= end, "truncated_token")
                        token = field(src, i, 2)
                        i += 2
                        shift = 12
                        while (1 << (16-shift)) < len(chunk):
                            shift -= 1
                        distance = (token >> shift)+1
                        count = (token & ((1 << shift)-1))+3
                        guard(distance <= len(chunk) and len(chunk)+count <= 4096, "invalid_reference")
                        for _ in range(count):
                            chunk.append(chunk[-distance])
                    else:
                        guard(len(chunk) < 4096, "chunk_overflow")
                        chunk.append(src[i])
                        i += 1
        guard(len(chunk) >= min(4096, needed-len(result)), "short_chunk")
        result.extend(chunk)
    return bytes(result[:needed])


def mappings(attr, cluster, capacity, special):
    i = field(attr, 32, 2)
    guard(64 <= i < len(attr), "invalid_runs")
    lcn, total, runs = 0, 0, []
    while i < len(attr) and attr[i]:
        width, delta = attr[i] & 15, attr[i] >> 4
        i += 1
        guard(1 <= width <= 8 and delta <= 8 and i+width+delta <= len(attr), "bad_run")
        count = field(attr, i, width)
        i += width
        guard(count > 0 and total+count <= capacity//cluster+16, "run_bounds")
        total += count
        if delta:
            lcn += int.from_bytes(attr[i:i+delta], "little", signed=True)
            guard(lcn >= 0 and (lcn+count)*cluster <= capacity, "run_bounds")
            address = lcn*cluster
        else:
            guard(special, "unflagged_hole")
            address = None
        i += delta
        runs.append((address, count*cluster))
    guard(i < len(attr) and field(attr, 16, 8)+total == field(attr, 24, 8)+1, "incomplete_runs")
    return runs


def stream(attrs, cluster, capacity):
    attrs = sorted(attrs, key=lambda a:field(a, 16, 8))
    first = attrs[0]
    flags = field(first, 12, 2)
    guard(flags in (0, 1, 0x8000, 0x8001), "special_stream")
    length, initialized = field(first, 48, 8), field(first, 56, 8)
    guard(0 < length <= capacity and initialized == length, "incomplete_runs")
    allocated, runs = 0, []
    for a in attrs:
        guard(len(a) >= 64 and a[8] == 1 and field(a, 12, 2) == flags and
              field(a, 16, 8)*cluster == allocated, "extent_continuation")
        fragment = mappings(a, cluster, capacity, bool(flags))
        allocated += sum(n for _,n in fragment)
        runs.extend(fragment)
    guard(length <= allocated, "short_stream")
    prev = 0
    for a, n in sorted((a,n) for a,n in runs if a is not None):
        guard(a >= prev, "overlapping_runs")
        prev = a+n
    if not flags & 1:
        out = []
        for a,n in runs:
            if length:
                out.append((a, min(length, n)))
                length -= out[-1][1]
        return initialized, out, None

    guard(cluster <= 4096 and field(first, 34, 2) == 4, "compression_unit")
    unit = 16*cluster
    out, parts, used, hole = [], [], 0, False
    for a,n in runs:
        while n and length:
            take = min(unit-used, n)
            if a is None:
                hole = True
            else:
                guard(not hole, "compression_layout")
                parts.append((a, take))
                a += take
            used += take
            n -= take
            if used == unit or (used >= length and not n and allocated % unit == used):
                size = min(length, unit)
                if not parts:
                    out.append((None, size))
                elif hole:
                    out.append((Packed(tuple(parts)), size))
                else:
                    rem = size
                    for pos, count in parts:
                        if rem:
                            out.append((pos, min(rem, count)))
                            rem -= out[-1][1]
                length -= size
                parts, used, hole = [], 0, False
                guard(len(out) <= 1_000_000, "compression_limit")
    guard(not length, "short_compression_unit")
    return initialized, out, None


def resolve_list(volume, raw, number, seq, attrs):
    """Follow verified references for names and the unnamed data stream only."""
    guard(number and hasattr(volume, "layout"), "unsupported_mft_list")
    if raw[8]:
        length, runs, _ = volume.runlist(raw)
        guard(length <= 4 << 20 and not field(raw, 12, 2), "attribute_list_limit")
        listing = b"".join(volume.read(a,n) for a,n in runs)
    else:
        listing = volume.value(raw)
    offset, found, cache = 0, [], {number: (seq, attrs)}
    while offset < len(listing):
        kind = field(listing, offset, 4)
        size = field(listing, offset+4, 2)
        guard(size >= 26 and offset+size <= len(listing), "invalid_list_entry")
        row = listing[offset:offset+size]
        offset += size
        guard(kind != 0xc0, "reparse_point")
        if kind not in (0x30, 0x80) or row[6]:
            continue
        ident, version = field(row, 16, 6), field(row, 22, 2)
        vcn, tag = field(row, 8, 8), field(row, 24, 2)
        if ident not in cache:
            guard(len(cache) < 4096 and ident >= 16, "extension_limit")
            ref = number | (seq << 48)
            actual, flags, attributes = volume.attributes(volume.mft_raw(ident), ident, ref)
            guard(actual == version and flags & 1 and all(field(a,0,4) != 0xc0 for a in attributes),
                  "stale_extension")
            cache[ident] = actual, attributes
        current, attributes = cache[ident]
        guard(current == version, "stale_reference")
        matches = [a for a in attributes if field(a, 0, 4) == kind and not a[9]
                   and field(a, 14, 2) == tag and (field(a,16,8) if a[8] else 0) == vcn]
        guard(len(matches) == 1, "ambiguous_attribute")
        found.append(matches[0])
    return found
