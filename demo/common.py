"""Made-up values the demo products share, so that their customers and cells match."""
REGIONS = ["NORTH", "SOUTH", "EAST", "WEST", "CENTRAL"]
PLANS = ["PREPAID_S", "PREPAID_L", "POSTPAID_M", "POSTPAID_XL"]


def customer_id(i: int) -> str:
    return f"C{i:04d}"


def msisdn(i: int) -> str:
    return f"+99900{i:05d}"


def imsi(i: int) -> str:
    return f"99999{i:010d}"


def region(i: int) -> str:
    return REGIONS[i % len(REGIONS)]


def cell_id(i: int) -> str:
    return f"CELL{i:03d}"


def spoil(rows: list[dict], key: str) -> list[dict]:
    """The bad file: a copy whose first 5 rows have no key, so that gate 1 stops the pipeline."""
    return [{**row, key: ""} if i < 5 else dict(row) for i, row in enumerate(rows)]
