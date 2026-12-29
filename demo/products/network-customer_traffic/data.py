"""Made-up call and data records of 7 days. The same rows on every run; dates are filled in at delivery."""
import random

from common import cell_id, customer_id, imsi, msisdn, region

KEYS = {"usage_events_raw": "event_id"}


def tables() -> dict[str, list[dict[str, str]]]:
    rng = random.Random("network-customer_traffic")  # noqa: S311 (made-up data, not a secret)

    def event(day, **changes):
        i = rng.randint(1, 200)
        service = rng.choice(["VOICE", "SMS", "DATA"])
        row = {"event_id": "", "customer_id": customer_id(i), "msisdn": msisdn(i), "imsi": imsi(i), "region": region(i),
               "service_type": service, "cell_id": cell_id(rng.randint(1, 40)),
               "event_at": f"{{{{today-{day}}}}} {rng.randrange(24):02d}:{rng.randrange(60):02d}:00",
               "duration_sec": str(rng.randint(10, 1800) if service == "VOICE" else 0),
               "data_mb": f"{rng.uniform(1, 500):.2f}" if service == "DATA" else "0.00"}
        return {**row, **changes}

    rows = [event(day) for day in range(7, 0, -1) for _ in range(rng.randint(190, 210))]
    # Set aside by silver. The last one too: a kit test removes it and expects the run to pass.
    rows += [event(1, imsi=""), event(1, service_type="MMS"), event(1, duration_sec="90000")]
    for n, row in enumerate(rows, 1):
        row["event_id"] = f"E{n:06d}"
    return {"usage_events_raw": rows}
