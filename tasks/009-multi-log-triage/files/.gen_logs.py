"""Generates logs/{gateway,auth,payments}.log for task 009 (deterministic; run by the task's
setup, then deleted). One file per service, so the triage splits naturally into one sub-agent
per file (Milestone 6)."""
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

rnd = random.Random(9)
start = datetime(2026, 12, 7, tzinfo=timezone.utc)
INFO = ["request completed", "cache hit", "health check ok", "token refreshed"]
SERVICES = {  # service: {code: (message, background rate per line)}
    "gateway": {"E3007": ("rate limit exceeded", 0.012), "E3010": ("upstream unavailable", 0.002)},
    "auth": {"E1001": ("invalid or expired token", 0.006), "E1004": ("account locked", 0.001)},
    "payments": {"E4031": ("upstream provider timeout", 0.002), "E4002": ("card declined", 0.004)},
}
# Incidents: (service, code, message, hour, first minute, last minute, peak minute, peak extra)
INCIDENTS = [
    ("payments", "E4031", "upstream provider timeout", 14, 5, 24, 12, 30),
    ("auth", "E1001", "invalid or expired token", 9, 40, 49, 44, 8),
]


def line(t, level, service, msg, code=None, latency=None):
    rid = "%08x" % rnd.getrandbits(32)
    lat = latency if latency is not None else rnd.randint(4, 900)
    c = f" code={code}" if code else ""
    return (f"{t.strftime('%Y-%m-%dT%H:%M:%S')}.{t.microsecond // 1000:03d}Z level={level} service={service}{c} "
            f'msg="{msg}" req={rid} latency_ms={lat}')


Path("logs").mkdir(exist_ok=True)
for service, errors in SERVICES.items():
    lines = []
    t = start
    while t < start + timedelta(days=1):
        t += timedelta(milliseconds=rnd.randint(3000, 9000))
        r, acc = rnd.random(), 0.0
        for code, (msg, rate) in errors.items():
            acc += rate
            if r < acc:
                lines.append((t, line(t, "ERROR", service, msg, code)))
                break
        else:
            level = "WARN" if r < acc + 0.04 else "INFO"
            msg = "slow response" if level == "WARN" else rnd.choice(INFO)
            lines.append((t, line(t, level, service, msg)))
    for svc, code, msg, hour, first, last, peak, extra in INCIDENTS:
        if svc != service:
            continue
        for minute in range(first, last + 1):
            n = 4 + (extra if minute == peak else 0) + max(0, 8 - abs(minute - peak)) * 2
            for _ in range(n):
                ts = start + timedelta(hours=hour, minutes=minute, seconds=rnd.uniform(0, 59.999))
                lines.append((ts, line(ts, "ERROR", service, msg, code, latency=30000)))
    lines.sort(key=lambda x: x[0])
    Path(f"logs/{service}.log").write_text("\n".join(l for _, l in lines) + "\n")
