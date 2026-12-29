"""Made-up cells and 3 days of hourly counters. The same rows on every run; dates are filled in at delivery."""
import random

from common import cell_id, region

KEYS = {"cells_raw": "cell_id", "cell_counters_raw": "cell_id"}
BUSY = {1, 5, 9, 13}  # congested in the evening
MISSING = (7, 2, 3)  # cell, day, hour: one reading never arrives, so the warning always shows


def tables() -> dict[str, list[dict[str, str]]]:
    rng = random.Random("network-cell_traffic")  # noqa: S311 (made-up data, not a secret)

    def cell(i, technology):
        return {"cell_id": cell_id(i), "site_name": f"Site {i:02d}", "region": region(i), "technology": technology,
                "latitude": f"{rng.uniform(1, 9):.6f}", "longitude": f"{rng.uniform(1, 9):.6f}", "capacity_mbps": str(rng.choice([150, 300, 600]))}

    cells = [cell(i, "5G" if i % 3 == 0 else "4G") for i in range(1, 41)]
    cells.append(cell(41, "3G"))  # set aside by silver, last, and without a reading
    counters = []
    for i in range(1, 41):
        for day in (3, 2, 1):
            for hour in range(24):
                if (i, day, hour) == MISSING:
                    continue
                load = rng.uniform(85, 97) if i in BUSY and 18 <= hour <= 21 else rng.uniform(10, 75)
                counters.append({"measured_at": f"{{{{today-{day}}}}} {hour:02d}:00:00", "cell_id": cell_id(i),
                                 "data_gb": f"{load * rng.uniform(1, 2):.2f}", "voice_minutes": f"{load * rng.uniform(5, 15):.2f}",
                                 "active_users": str(int(load * rng.uniform(2, 6))), "load_pct": f"{load:.2f}"})
    return {"cells_raw": cells, "cell_counters_raw": counters}
