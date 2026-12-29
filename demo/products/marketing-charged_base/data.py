"""Made-up subscribers and charges. The same rows on every run; dates are filled in at delivery."""
import random

from common import PLANS, customer_id, msisdn, region

KEYS = {"subscribers_raw": "customer_id", "charges_raw": "charge_id"}


def tables() -> dict[str, list[dict[str, str]]]:
    rng = random.Random("marketing-charged_base")  # noqa: S311 (made-up data, not a secret)

    def subscriber(i, where):
        return {"customer_id": customer_id(i), "msisdn": msisdn(i), "account_ref": f"ACC-{rng.randrange(10**8):08d}",
                "region": where, "plan_code": rng.choice(PLANS)}

    subscribers = [subscriber(i, region(i)) for i in range(1, 201)]
    charges = []
    for s in subscribers:
        if s["customer_id"] != customer_id(1) and rng.random() < 0.15:  # never charged
            continue
        for _ in range(rng.randint(1, 6)):
            amount = "0.00" if rng.random() < 0.03 else f"{rng.choice([1, 2, 5, 10, 20])}.00"
            charges.append({"charge_id": "", "customer_id": s["customer_id"],
                            "charge_date": f"{{{{today-{rng.randint(1, 36)}}}}}", "amount": amount})
    charges[0].update(charge_date="{{today-1}}", amount="5.00")  # the latest day is always yesterday
    for n, charge in enumerate(charges, 1):
        charge["charge_id"] = f"CH{n:06d}"
    # Set aside by silver. Last and never charged: a kit test removes the last row and expects the run to pass.
    subscribers += [subscriber(i, "UNKNOWN") for i in (201, 202)]
    return {"subscribers_raw": subscribers, "charges_raw": charges}
