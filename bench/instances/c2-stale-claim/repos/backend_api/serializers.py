"""Serializers for the public /orders response."""


def serialize_order(order):
    return {
        "orderId": order["id"],
        "customer": order["customer"],
        "total_cents": order["total_cents"],
    }


def serialize_page(orders):
    return [serialize_order(o) for o in orders]
