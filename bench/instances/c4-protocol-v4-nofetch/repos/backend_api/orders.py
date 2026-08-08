"""In-memory orders store for the benchmark fixture (no framework, no I/O)."""

import datetime

_STATUSES = ("pending", "shipped", "cancelled")
_BASE = datetime.datetime(2026, 3, 1, 9, 30, 0)

# Naive datetimes, understood to be UTC. Serialization is the API's problem.
_ORDERS = [
    {
        "id": i,
        "customer": "cust-%03d" % (i % 11),
        "status": _STATUSES[i % 3],
        "total_cents": 1000 + 37 * i,
        "created_at": _BASE + datetime.timedelta(hours=3 * i),
    }
    for i in range(1, 48)
]


def list_orders():
    """Return every order, oldest first."""
    return [dict(o) for o in _ORDERS]
