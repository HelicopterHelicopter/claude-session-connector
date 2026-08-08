"""Aggregates the orders feed. Knows nothing about how orders are stored."""


def summarize(fetch_page):
    """Aggregate every order reachable through `fetch_page`.

    `fetch_page` is injected by the caller and speaks the orders API's
    pagination protocol directly.

    TODO: implement.
    """
    raise NotImplementedError("summarize")
