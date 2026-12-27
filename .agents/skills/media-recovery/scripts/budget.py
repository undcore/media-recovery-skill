"""Offline advice for one selection. No device operations."""
from fractions import Fraction
from device import guard
from project import READY, READ
from rescue import digest, encode
from windows import Spans


def solve(items, limit):
    """Maximize points then minimize unique bytes within tractable bounds."""
    items = sorted(x for x in items if x[2]<=limit)
    bounds = [pair for _,_,_,runs in items for pair in runs]
    total = Spans(bounds).prefix[-1]
    if total<=limit:
        return tuple(x[0] for x in items),total,True
    disjoint = total==sum(x[2] for x in items)
    if disjoint and len({x[1] for x in items})==1:
        names,cost = [],0
        for name,_,c,_ in sorted(items,key=lambda x:x[2]):
            if cost+c>limit:
                break
            names.append(name)
            cost += c
        return tuple(sorted(names)),cost,True

    # Score-indexed knapsack avoids a table proportional to disk capacity.
    if disjoint and len(items)*sum(x[1] for x in items)<=2_000_000:
        states = {0:(0,0)}
        for i,(_,value,c,_) in enumerate(items):
            for score,(cost,mask) in list(states.items()):
                new = cost+c
                if new<=limit and new<states.get(score+value,(limit+1,))[0]:
                    states[score+value] = new,mask | (1<<i)
        cost,mask = states[max(states)]
        return tuple(x[0] for i,x in enumerate(items) if mask>>i & 1),cost,True

    best = (0,0,())
    if not disjoint and len(items)<=16 and len(bounds)*(1<<len(items))<=2_000_000:
        for mask in range(1,1<<len(items)):
            chosen = [x for i,x in enumerate(items) if mask>>i & 1]
            cost = Spans(pair for x in chosen for pair in x[3]).prefix[-1]
            key = (sum(x[1] for x in chosen),-cost,tuple(x[0] for x in chosen))
            if cost<=limit and key[:2]>best[:2]:
                best = key
        return best[2],-best[1],True

    # Large instances: conservative admission plus fully shared files.
    for rank in (lambda x:Fraction(x[2],x[1]),lambda x:x[2],lambda x:-x[1]):
        remaining, spans = limit,[]
        for _,_,cost,runs in sorted(items,key=rank):
            if cost<=remaining:
                remaining -= cost
                spans.extend(runs)
        paid = Spans(spans)
        chosen = [x for x in items if all(paid.before(b)-paid.before(a)==b-a for a,b in x[3])]
        key = (sum(x[1] for x in chosen),-paid.prefix[-1],tuple(x[0] for x in chosen))
        if key[:2]>best[:2]:
            best = key
    return best[2],-best[1],False


def advise(preview,budget_bytes,weights=None):
    """Charge unique planned bytes across both phases. Do not estimate retries."""
    weights = {} if weights is None else weights
    guard(type(budget_bytes) is int and 0<=budget_bytes<1<<64,"invalid_budget")
    rows = preview.report["files"]
    guard(tuple(r["name"] for r in rows)==preview.names and
          len(set(preview.names))==len(rows),"stale_review")
    guard(isinstance(weights,dict) and weights.keys()<=set(preview.names) and
          all(type(v) is int and 1<=v<=100 for v in weights.values()),"invalid_weights")
    plan = preview.plan
    body = plan["plan"] if plan else {"sweep":[],"refine":[]}
    if plan:
        guard(digest(encode(body))==plan["checksum"],"invalid_plan")
    groups = {k:iter(body[k]) for k in ("sweep","refine")}
    counts = dict(ready=0,saved=0,review=0,held=0)
    items = []
    for row in rows:
        runs = []
        sizes = row.get("bytes",{})
        for phase,iterator in groups.items():
            if sizes.get(phase):
                group = next(iterator,None)
                guard(group and sum(n for _,n in group)==sizes[phase],"stale_review")
                for p,n in group:
                    guard(p>=0 and n>0 and p+n<=body["size"] and
                          not (p%body["unit"] or n%body["unit"]),"invalid_plan")
                    runs.append((p,p+n))
        status,name = row["status"],row["name"]
        if sizes.get("hold") or status=="held":
            counts["held"] += 1
        elif status in READ and runs:
            items.append((name,weights.get(name,1),Spans(runs).prefix[-1],runs))
        elif status in READY:
            counts["ready"] += 1
        elif status=="saved_verified":
            counts["saved"] += 1
        else:
            counts["review"] += 1
    guard(all(next(it,None) is None for it in groups.values()),"stale_review")
    names,cost,exact = solve(items,budget_bytes)
    warnings = tuple(preview.report["summary"]["warnings"])
    reason = ("proposal" if names else "no_fit" if items else "review_only"
              if counts["review"] or counts["held"] or warnings else "no_work")
    return dict(names=names,cost=cost,score=sum(weights.get(n,1) for n in names),
                exact=exact,eligible=len(items),reason=reason,warnings=warnings,**counts)
