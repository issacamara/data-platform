"""Made-up top-ups of 30 days. The same rows on every run; dates are filled in at delivery."""
import random

from common import customer_id, msisdn, region

KEYS = {"topups_raw": "topup_id"}


def tables() -> dict[str, list[dict[str, str]]]:
    rng = random.Random("marketing-top_ups")  # noqa: S311 (made-up data, not a secret)

    def topup(day, **changes):
        i = rng.randint(1, 200)
        row = {"topup_id": "", "topup_at": f"{{{{today-{day}}}}} {rng.randint(7, 22):02d}:{rng.randrange(60):02d}:00",
               "customer_id": customer_id(i), "msisdn": msisdn(i), "payment_ref": f"P{rng.randrange(10**6):06d}",
               "channel": rng.choice(["APP", "SHOP", "USSD", "VOUCHER"]), "region": region(i),
               "amount": f"{rng.choice([1, 2, 5, 10, 20, 50])}.00", "currency": "EUR"}
        return {**row, **changes}

    rows = [topup(day) for day in range(30, 0, -1) for _ in range(rng.randint(60, 75))]
    # Set aside by silver. The last one too: a kit test removes it and expects the run to pass.
    rows += [topup(1, amount="0.00"), topup(1, amount="900.00"), topup(1, channel="KIOSK"), topup(1, currency="")]
    for n, row in enumerate(rows, 1):
        row["topup_id"] = f"T{n:05d}"
    return {"topups_raw": rows}
