import json, random, datetime, pathlib
root = pathlib.Path(__file__).parent / "demo"
for sub in ("logs", "data", "src"):
    (root / sub).mkdir(parents=True, exist_ok=True)
rnd = random.Random(20261220)
levels = ["INFO"]*12 + ["WARN"]*2 + ["ERROR"]
msgs = [
 "order {oid} accepted items={n} total={amt}",
 "payment gateway responded 200 in {ms}ms for order {oid}",
 "inventory reserved {n} units for order {oid}",
 "order {oid} picked and packed at warehouse {wh}",
 "shipping label generated for order {oid} via carrier {c}",
 "order {oid} delivered signature={sig}",
 "cache miss key=order:{oid} rebuilt in {ms}ms",
 "retrying carrier {c} for order {oid} attempt={a}",
 "payment gateway timeout after {ms}ms for order {oid}",
 "dead-letter queue depth {n} consumer=shipping",
]
t = datetime.datetime(2026, 3, 1, 0, 0, 0)
lines = []
for i in range(5000):
    t += datetime.timedelta(seconds=rnd.randint(1, 40))
    lvl = rnd.choice(levels)
    oid = 1000 + i
    if i == 2718:
        lvl = "ERROR"
        msg = "payment gateway timeout after 30000ms for order 3718"
    else:
        m = rnd.choice(msgs)
        msg = m.format(oid=oid, n=rnd.randint(1, 6), amt=rnd.randint(5, 900), ms=rnd.randint(5, 30000),
                       wh=rnd.choice("ABC"), c=rnd.choice(["UPS","DHL","FedEx"]), sig=rnd.choice(["A1","B2","C3"]),
                       a=rnd.randint(1, 4))
    lines.append(f"{t:%Y-%m-%dT%H:%M:%S} {lvl:5s} svc=orders req={rnd.getrandbits(32):08x} {msg}")
(root / "logs" / "orders.log").write_text(chr(10).join(lines) + chr(10), encoding="utf-8")

ev = []
for i in range(3000):
    ev.append(json.dumps({"ts": f"2026-03-01T{(i//3600)%24:02d}:{(i//60)%60:02d}:{i%60:02d}Z",
        "event": rnd.choice(["order.created","order.paid","order.shipped","order.cancelled","cart.updated"]),
        "order_id": 1000 + i, "amount": round(rnd.uniform(5, 900), 2),
        "currency": "EUR", "channel": rnd.choice(["web","mobile","partner"]),
        "latency_ms": rnd.randint(3, 1800), "ok": rnd.random() > 0.04}, ensure_ascii=False))
(root / "data" / "events.jsonl").write_text(chr(10).join(ev) + chr(10), encoding="utf-8")

src = ["'''Order service: pricing, payment capture and refunds.'''", "import logging", "", "log = logging.getLogger(__name__)", ""]
for f in range(1, 61):
    src += [f"def helper_{f}(order, ctx):", f"    '''Step {f} of the order pipeline.'''",
            "    total = order.get('total', 0)", "    if total < 0:", "        raise ValueError('negative total')",
            f"    return total + {f} * ctx.get('fee', 1)", ""]
src += ["def refund_order(order, amount, reason):", "    '''Refund part or all of an order.'''",
        "    if amount > order['total']:", "        raise ValueError('refund exceeds total')",
        "    log.info('refund %s %s', order['id'], amount)", "    if amount > 500:", "        log.warning('manual review for refund > 500')",
        "    return {'id': order['id'], 'refunded': amount, 'reason': reason}", ""]
while len(src) < 700:
    src.append(f"# padding note {len(src)}: see docs/orders.md")
(root / "src" / "orders.py").write_text(chr(10).join(src) + chr(10), encoding="utf-8")
for p in root.rglob("*"):
    if p.is_file(): print(f"{p.relative_to(root)}  {p.stat().st_size} bytes  {len(p.read_text(encoding='utf-8').splitlines())} lines")
