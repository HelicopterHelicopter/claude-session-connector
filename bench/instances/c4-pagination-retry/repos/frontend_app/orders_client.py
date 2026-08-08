"""Client for the orders API."""


class TransientError(Exception):
    """Raised by a transport when a call failed but may succeed on retry."""


def fetch_orders(transport, attempts=3):
    """Call the transport once and return its value.

    TODO: retry on TransientError.
    """
    return transport()


def fetch_all_orders(transport):
    """Return a flat list of every order id, paging through the API.

    `transport(limit, offset)` returns one page of the orders API.

    TODO: implement.
    """
    raise NotImplementedError("fetch_all_orders")
