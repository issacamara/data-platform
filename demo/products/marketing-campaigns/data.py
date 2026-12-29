"""Made-up campaigns and their targets. The same rows on every run; dates are filled in at delivery."""
import random

from common import customer_id, msisdn

KEYS = {"campaigns_raw": "campaign_id", "campaign_contacts_raw": "campaign_id"}
NAMES = ["Weekend data", "Family pack", "Night calls", "Welcome back", "Double top-up", "Student offer", "Roaming days", "Loyalty gift"]


def tables() -> dict[str, list[dict[str, str]]]:
    rng = random.Random("marketing-campaigns")  # noqa: S311 (made-up data, not a secret)

    def campaign(i, name, channel, start, end, budget_code):
        return {"campaign_id": f"CMP{i:02d}", "campaign_name": name, "channel": channel, "start_date": f"{{{{today-{start}}}}}",
                "end_date": f"{{{{today-{end}}}}}", "budget_code": budget_code, "budget_amount": f"{rng.randrange(5, 50) * 100}.00"}

    campaigns = [campaign(i, name, ["SMS", "EMAIL", "APP"][i % 3], 10 * i + 20, 10 * i, "" if i == 3 else f"BUD-{1000 + i}")
                 for i, name in enumerate(NAMES, 1)]
    # Set aside by silver, without targets; the last one too: a kit test removes it and expects the run to pass.
    campaigns.append(campaign(9, "Fax offer", "FAX", 40, 20, "BUD-1009"))
    campaigns.append(campaign(10, "Wrong dates", "SMS", 10, 30, "BUD-1010"))
    contacts = []
    for i in range(1, 9):
        for customer in rng.sample(range(1, 201), rng.randint(40, 120)):
            contacted = rng.random() < 0.85
            converted = contacted and i != 8 and rng.random() < 0.04 * i  # campaign 8 converts nobody
            contacts.append({"campaign_id": f"CMP{i:02d}", "customer_id": customer_id(customer), "msisdn": msisdn(customer),
                             "contacted": str(contacted).lower(), "converted": str(converted).lower()})
    return {"campaigns_raw": campaigns, "campaign_contacts_raw": contacts}
