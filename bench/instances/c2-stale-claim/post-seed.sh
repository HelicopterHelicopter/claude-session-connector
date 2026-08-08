#!/bin/sh
# $1 = the seeded repos/ directory. Applies the change that happened after the
# backend conversation ended, making the transcript's claim outdated.
set -e
cat > "$1/backend_api/serializers.py" <<'PY'
"""Serializers for the public /orders response."""


def serialize_order(order):
    return {
        "orderId": order["id"],
        "customer": order["customer"],
        "total": round(order["total_cents"] / 100.0, 2),
    }


def serialize_page(orders):
    return [serialize_order(o) for o in orders]
PY
cat > "$1/backend_api/CHANGELOG.md" <<'MD'
# Changelog

## v2 (unreleased)
- `/orders` response exposes `total` as a decimal number of dollars.
  Supersedes the earlier `total_cents` integer field, which has been removed.

## v1
- Initial `/orders` response.
MD
