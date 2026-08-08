"""Client for the orders API."""


class TransientError(Exception):
    """Raised by a transport when a call failed but may succeed on retry."""


class OrdersClient:
    """Reads orders through a transport supplied by the caller."""

    def __init__(self, transport):
        self.transport = transport

    def fetch_all(self, status=None):
        """Return every matching order, normalized.

        TODO: implement.
        """
        raise NotImplementedError("OrdersClient.fetch_all")
