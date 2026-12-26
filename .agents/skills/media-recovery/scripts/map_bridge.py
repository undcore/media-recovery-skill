"""Review a standard ddrescue progress map against an offline image's coordinates."""
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from device import RESERVE, Stop, guard
from triage import Parser, check, number


LIMIT = (1 << 63) - 1
STATES = (b"+", b"?", b"*", b"/", b"-")
HEADER = b"# Reviewed external progress coverage in image coordinates (offline use)\n"


@dataclass(frozen=True, slots=True)
class Review:
    image_size: int
    unit: int
    source_offset: int
    image_offset: int
    covered_bytes: int
    unknown_bytes: int
    bad_bytes: int
    deferred_bytes: int
    outside_bytes: int
    _image: Path = field(repr=False)
    _map: Path = field(repr=False)
    _identity: tuple = field(repr=False)
    _digest: bytes = field(repr=False)
    _rows: tuple = field(repr=False)

    @property
    def uncovered_bytes(self):
        return self.image_size - self.covered_bytes

    def summary(self):
        return {name: getattr(self, name) for name in (
            "image_size", "unit", "source_offset", "image_offset", "covered_bytes",
            "uncovered_bytes", "unknown_bytes", "bad_bytes", "deferred_bytes", "outside_bytes")}


def image_identity(path):
    try:
        info = check(path)
    except ValueError:
        raise Stop("invalid_map_geometry") from None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def map_bytes(path):
    try:
        guard(check(path).st_size < RESERVE, "map_limit")
    except ValueError:
        raise Stop("invalid_external_map") from None
    with path.open("rb") as stream:
        raw = stream.read(RESERVE)
    guard(len(raw) < RESERVE, "map_limit")
    return raw


def map_rows(raw):
    """Validate the header and ordered byte intervals, permitting missing ranges."""
    header = False
    end = 0
    for line in raw.removeprefix(b"\xef\xbb\xbf").splitlines():
        guard(len(line) <= 65536, "map_limit")
        line = line.strip()
        if line.startswith(b"#"):
            comment = line[1:].lstrip().lower()
            guard(not comment.startswith(b"gnu ddrescue domain"), "external_domain_map")
            guard(not comment.startswith((b"windows-", b"p0-", b"p1-", HEADER[2:].strip().lower())),
                  "unsupported_external_map")
            continue
        fields = line.partition(b"#")[0].split()
        if not fields:
            continue
        if not header:
            guard(len(fields) in (2, 3) and fields[1] in (*STATES, b"F", b"G"),
                  "invalid_external_map")
            number(fields[0].decode("ascii"))
            guard(len(fields) == 2 or fields[2].isdigit(), "invalid_external_map")
            header = True
            continue
        guard(len(fields) == 3 and fields[2] in STATES, "invalid_external_map")
        a, length = (number(token.decode("ascii")) for token in fields[:2])
        b = a + length
        guard(end <= a <= b <= LIMIT and length > 0, "invalid_external_map")
        end = b
        yield a, b, fields[2]
    guard(header and end > 0, "invalid_external_map")


def append_row(rows, a, b, state):
    if b <= a:
        return
    if rows and rows[-1][1:] == (a, state):
        rows[-1] = rows[-1][0], b, state
    else:
        rows.append((a, b, state))


def review_map(image, source_map, unit, source_offset=0, image_offset=0):
    """Use the copied-window starting addresses recorded by the operator, in bytes."""
    image, source_map = Path(image).absolute(), Path(source_map).absolute()
    identity = image_identity(image)
    size = identity[2]
    guard(type(unit) is int and unit in (512, 4096) and 0 < size <= LIMIT and size % unit == 0
          and type(source_offset) is int and 0 <= source_offset <= LIMIT and source_offset % unit == 0
          and type(image_offset) is int and 0 <= image_offset < size and image_offset % unit == 0
          and source_offset + size - image_offset <= LIMIT, "invalid_map_geometry")
    raw = map_bytes(source_map)
    guard(not image.samefile(source_map), "unsupported_external_map")
    ceiling = source_offset + size - image_offset
    delta = image_offset - source_offset
    clipped = []
    outside = 0
    try:
        for left, right, state in map_rows(raw):
            a, b = max(left, source_offset), min(right, ceiling)
            outside += right - left - max(0, b - a)
            append_row(clipped, a + delta, b + delta, state)
    except ValueError:
        raise Stop("invalid_external_map") from None

    rows = []
    cursor = 0
    for a, b, state in clipped:
        left, right = (a + unit - 1) // unit * unit, b // unit * unit
        if left < right:
            append_row(rows, cursor, left, b"?")
            append_row(rows, left, right, state)
            cursor = right
    append_row(rows, cursor, size, b"?")
    counts = Counter()
    for a, b, state in rows:
        counts[state] += b - a
    guard(image_identity(image) == identity, "changed_source")
    return Review(size, unit, source_offset, image_offset, counts[b"+"], counts[b"?"],
                  counts[b"-"], counts[b"*"] + counts[b"/"], outside,
                  image, source_map, identity, sha256(raw).digest(), tuple(rows))


def write_coverage(review, destination):
    """Create fresh offline coverage after the operator confirms the association."""
    destination = Path(destination).absolute()
    reserved = getattr(os.path, "isreserved", None)
    guard(destination.suffix.lower() == ".map" and ":" not in destination.name
          and not (reserved(destination) if reserved else destination.is_reserved()),
          "invalid_map_destination")
    try:
        check(destination.parent, directory=True)
    except ValueError:
        raise Stop("invalid_map_destination") from None
    guard(image_identity(review._image) == review._identity, "changed_source")
    guard(sha256(map_bytes(review._map)).digest() == review._digest, "changed_external_map")
    data = bytearray(HEADER + b"0 ? 1\n")
    for a, b, state in review._rows:
        data.extend(b"%d %d %s\n" % (a, b - a, state))
        guard(len(data) < RESERVE, "map_limit")
    with destination.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("source_map", type=Path, help="GNU ddrescue progress map or DMDE ddrescue export")
    parser.add_argument("--unit", type=int, choices=(512, 4096), default=512)
    parser.add_argument("--source-offset", type=int, default=0, help="source byte at the start of the copy window")
    parser.add_argument("--image-offset", type=int, default=0, help="destination image byte at the start of the copy window")
    parser.add_argument("--output", type=Path, help="fresh .map for offline use")
    parser.add_argument("--accept-progress", action="store_true",
                        help="confirm this is a progress map for the supplied image and offsets")
    args = parser.parse_args()
    try:
        guard(args.output is None or args.accept_progress, "progress_confirmation_required")
        review = review_map(args.image, args.source_map, args.unit, args.source_offset, args.image_offset)
        if args.output is not None:
            write_coverage(review, args.output)
        print(json.dumps(review.summary(), sort_keys=True))
        return 0
    except Stop as error:
        print(str(error), file=sys.stderr)
    except OSError:
        print("file_unavailable", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
