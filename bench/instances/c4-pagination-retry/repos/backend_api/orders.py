"""In-memory orders store for the benchmark fixture (no framework, no I/O)."""

_ORDERS = [
    {"id": i, "customer": "cust-%03d" % (i % 7), "total_cents": 1000 + i}
    for i in range(1, 24)
]


def list_orders():
    """Return every order, oldest first."""
    return list(_ORDERS)
