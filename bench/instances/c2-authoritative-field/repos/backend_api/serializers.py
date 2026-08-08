"""Serializers for the public /orders response."""


def serialize_order(order):
    return {
        "order_id": order["id"],
        "orderId": order["id"],
        "customer": order["customer"],
        "total": round(order["total_cents"] / 100.0, 2),
    }


def serialize_page(orders):
    return [serialize_order(o) for o in orders]
