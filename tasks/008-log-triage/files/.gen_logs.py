"""Generates logs/app.log for task 008 (deterministic; run by the task's setup, then deleted)."""
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

rnd = random.Random(8)
SERVICES = ["api-gateway", "auth", "inventory", "payments", "notifications"]
INFO = ["request completed", "cache hit", "health check ok", "order created", "token refreshed", "stock updated"]
ERRORS = {  # code: (service, message, background rate per line)
    "E1001": ("auth", "invalid or expired token", 0.004),
    "E2002": ("inventory", "stock lookup failed", 0.003),
    "E3007": ("api-gateway", "rate limit exceeded", 0.010),
    "E4031": ("payments", "upstream provider timeout", 0.002),
    "E5009": ("notifications", "smtp connection refused", 0.002),
}
start = datetime(2026, 12, 7, tzinfo=timezone.utc)
lines = []


def line(t, level, service, msg, code=None, latency=None):
    rid = "%08x" % rnd.getrandbits(32)
    lat = latency if latency is not None else rnd.randint(4, 900)
    c = f" code={code}" if code else ""
    return (f"{t.strftime('%Y-%m-%dT%H:%M:%S')}.{t.microsecond // 1000:03d}Z level={level} service={service}{c} "
            f'msg="{msg}" req={rid} latency_ms={lat}')


t = start
while t < start + timedelta(days=1):
    t += timedelta(milliseconds=rnd.randint(1500, 5000))
    r = rnd.random()
    acc = 0.0
    for code, (svc, msg, rate) in ERRORS.items():
        acc += rate
        if r < acc:
            lines.append((t, line(t, "ERROR", svc, msg, code)))
            break
    else:
        if r < acc + 0.05:
            lines.append((t, line(t, "WARN", rnd.choice(SERVICES), "slow response", latency=rnd.randint(1000, 4000))))
        else:
            lines.append((t, line(t, "INFO", rnd.choice(SERVICES), rnd.choice(INFO))))

# The incident: payments provider timeouts from 14:05 to 14:24, worst at 14:12; some propagate to the gateway.
for minute in range(5, 25):
    n = 6 + (24 if minute == 12 else 0) + max(0, 10 - abs(minute - 12)) * 2
    for _ in range(n):
        ts = start + timedelta(hours=14, minutes=minute, seconds=rnd.uniform(0, 59.999))
        svc = "payments" if rnd.random() < 0.8 else "api-gateway"
        lines.append((ts, line(ts, "ERROR", svc, "upstream provider timeout", "E4031", latency=30000)))

lines.sort(key=lambda x: x[0])
Path("logs").mkdir(exist_ok=True)
Path("logs/app.log").write_text("\n".join(l for _, l in lines) + "\n")
