"""Bounded consistency checks for offline copies. No extraction or file execution."""
import io
import struct
import zipfile
import zlib

from device import MIB
from ntfs_streams import Packed

LIMIT = 32*MIB
STRONG = {"size_mismatch", "covered_mismatch", "png_crc_mismatch", "zip_crc_mismatch",
          "zip_stream_error"}
PNG = b"\x89PNG\r\n\x1a\n"


def png(data):
    pos = 8
    payload = False
    for i in range(4096):
        if pos+12 > len(data):
            break
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos+8+size
        if end+4 > len(data) or (not i and (kind != b"IHDR" or size != 13)):
            break
        if zlib.crc32(memoryview(data)[pos+4:end]) != struct.unpack_from(">I", data, end)[0]:
            return "png_crc_mismatch"
        pos = end+4
        payload |= kind == b"IDAT"
        if kind == b"IEND":
            if not size and payload and pos == len(data):
                return "png_crc_ok"
            break
    return "inconclusive"


def archive(data):
    # Check the central directory size before allowing ZipFile to allocate member objects.
    end = data.rfind(b"PK\x05\x06", max(0, len(data)-65557))
    if end < 0 or end+22 > len(data):
        return "inconclusive"
    disk, start, here, count, length, offset, comment = struct.unpack_from("<4H2IH", data, end+4)
    if (disk or start or here != count or not 0 < count <= 512 or length > 512*1024
            or offset+length != end or end+22+comment != len(data)
            or data[max(0,end-20):end-16] == b"PK\x06\x07"):
        return "inconclusive"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            items = z.infolist()
            if (len(items) != count or sum(m.file_size for m in items) > 64*MIB
                    or sum(m.compress_size for m in items) > LIMIT
                    or any(m.flag_bits & 1 or m.compress_type not in (0,8) for m in items)):
                return "inconclusive"
            for item in items:
                with z.open(item) as stream:
                    total = 0
                    while block := stream.read(65536):
                        total += len(block)
                    if total != item.file_size:
                        return "inconclusive"
        return "zip_crc_ok"
    except zipfile.BadZipFile as exc:
        if str(exc).startswith("Bad CRC-32 for file "):
            return "zip_crc_mismatch"
    except zlib.error:
        return "zip_stream_error"
    except (ValueError, NotImplementedError, RuntimeError, EOFError, struct.error, OverflowError):
        pass
    return "inconclusive"


def embedded(stream, size):
    if size > LIMIT:
        return "unchecked"
    stream.seek(0)
    head = stream.read(8)
    if head != PNG and not head.startswith(b"PK\x03\x04"):
        return "unchecked"
    data = head+stream.read(size)
    if len(data) != size:
        return "inconclusive"
    return png(data) if head == PNG else archive(data)


def fill_at_gap(stream, parts, unit):
    """Weak evidence only. Require varied, known data on both sides of an entire gap."""
    pos = 0
    for i, (addr,n,known) in enumerate(parts):
        left = pos
        pos += n
        if (known or isinstance(addr, Packed) or not i or i+1 == len(parts)
                or not unit <= n <= MIB or n % unit or left % unit):
            continue
        if not all(ok and k >= 128 and isinstance(a,int)
                   for a,k,ok in (parts[i-1],parts[i+1])):
            continue
        stream.seek(left-128)
        before, body, after = stream.read(128), stream.read(n), stream.read(128)
        if (len(body) == n and (body.count(0) == n or body.count(255) == n)
                and len(set(before)) >= 24 and len(set(after)) >= 24):
            return True
    return False
