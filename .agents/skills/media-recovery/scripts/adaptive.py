"""Opt-in Windows range scheduling. Checkpoints remain ordered by device address."""
from collections import deque
import errno
import heapq
import time

from device import BATCH, MIB, RESERVE, Stop, append, guard
from rescue import digest


def schedule(parts, groups, target, reverse=False):
    """Assign each selected sector once, including overlaps after sector rounding."""
    spans = sorted((a, b, cost, i) for i,(cost, pairs) in enumerate(groups) for a,b in pairs)
    active, tasks, fixed = [], [], []
    j = 0
    for pos, n, state, checksum in parts:
        if state != target:
            fixed.append((pos, n, state, checksum))
            continue
        end = pos+n
        while pos < end:
            while j < len(spans) and spans[j][0] <= pos:
                _, b, cost, i = spans[j]
                heapq.heappush(active, (cost, i, b))
                j += 1
            while active and active[0][2] <= pos:
                heapq.heappop(active)
            guard(active, "outside_groups")
            cost, group, b = active[0]
            right = min(end, b, spans[j][0] if j < len(spans) else end)
            tasks.append((cost, pos, group, right-pos))
            pos = right
    if reverse:
        tasks.sort(key=lambda item:-item[1])
    else:
        tasks.sort()
    return fixed, deque((p, n, g) for _,p,g,n in tasks)


def copy(disk, image, parts, save, space, stopped, *, refine, groups, meter=None, reverse=False):
    """Prefer short file groups, cool down slow groups and narrow prior failures."""
    state = "*" if refine else "?"
    done, queue = schedule(parts, groups, state, reverse)
    delayed, cool = deque(), set()
    cap = 65536 if refine else MIB
    floor = max(disk.unit, 16384)
    streak = errors = attempts = recovered = slow = 0
    last, committed = time.monotonic(), 0
    reason = "finished"

    def snapshot():
        rows = done + [(p,n,state,"-") for work in (queue, delayed) for p,n,_ in work]
        result, cursor = [], 0
        for row in sorted(rows):
            guard(cursor == row[0] and row[1] > 0, "invalid_schedule")
            # Adjacent retry children are distinct requests across checkpoints.
            if row[2].lstrip("!") == "*":
                result.append(row)
            else:
                append(result, *row)
            cursor += row[1]
        guard(cursor == disk.size, "incomplete_schedule")
        return result

    while queue or delayed:
        if stopped():
            reason = "paused"
            break
        work = queue if queue else delayed
        pos, size, group = work[0]
        if work is queue and group in cool:
            delayed.append(queue.popleft())
            continue
        n = min(size, cap)
        remainder = pos if reverse else pos+n
        if reverse:
            pos += size-n
        if space() < RESERVE+n:
            reason = "space"
            break
        start = time.monotonic()
        attempts += 1
        try:
            data = meter.read(disk.read,pos,n) if meter else disk.read(pos,n)
            guard(len(data) == n, "short_read")
        except Stop as exc:
            reason = str(exc)
            break
        except OSError as exc:
            if exc.errno != errno.EIO:
                reason = "source_unavailable"
                break
            streak += 1
            errors += 1
            if meter:
                meter.errors = errors
            if streak >= 16 or errors >= 128 or time.monotonic()-start >= 10:
                reason = "error_limit"
                break
            cool.add(group)
            cap = max(floor, cap//4)
            if refine and n > disk.unit:
                # Keep siblings separate, so a known-good prefix is never retried.
                piece = max(disk.unit, (n//(4*disk.unit))*disk.unit)
                work.popleft()
                if size > n:
                    work.appendleft((remainder, size-n, group))
                offsets = range(0, n, piece)
                for offset in (offsets if reverse else reversed(offsets)):
                    work.appendleft((pos+offset, min(piece,n-offset), group))
                continue
            done.append((pos, n, "-" if refine else "*", "-"))
            if meter:
                meter.mark(pos,n,done[-1][2])
        else:
            streak = 0
            elapsed = time.monotonic()-start
            if elapsed >= .1:
                slow += 1
                cool.add(group)
                # Keep fast groups on the large transfer size.
                if work is delayed:
                    cap = max(floor, cap//2)
            elif elapsed < .025:
                cap = min(65536 if refine else MIB, cap*2)
            start_write = time.perf_counter()
            image.seek(pos)
            guard(image.write(data) == n, "short_write")
            if meter:
                meter.cost["write"] += time.perf_counter()-start_write
                checksum = meter.call("hash",digest,data)
                meter.mark(pos,n,"+")
            else:
                checksum = digest(data)
            done.append((pos, n, "+", checksum))
            recovered += n
        work.popleft()
        if size > n:
            work.appendleft((remainder, size-n, group))
        if time.monotonic()-start >= 10:
            reason = "slow_read"
            break
        if (recovered-committed >= BATCH or time.monotonic()-last >= 30 or
                attempts % 2048 == 0):
            save(snapshot(), "checkpoint")
            last, committed = time.monotonic(), recovered
    final = snapshot()
    if reason == "finished" and any(s != "+" for _,_,s,_ in final):
        reason = "partial"
    save(final, reason)
    return dict(status=reason, read_requests=attempts, errors=errors, total_bytes=disk.size,
                slow_requests=slow, deferred_groups=len(cool),
                finished_bytes=sum(n for _,n,s,_ in final if s == "+"))
