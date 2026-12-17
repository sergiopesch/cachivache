"""The one product record every shop source is normalised into (ADR 0004 step C)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class Product:
    brand: str
    name: str
    url: str  # https product page on the brand's own site
    price: Decimal | None = None
    currency: str | None = None  # ISO 4217
    in_stock: bool | None = None  # None: the page does not say
    sizes: tuple[str, ...] = ()  # sizes the page lists
    sizes_in_stock: tuple[str, ...] = ()
    images: tuple[str, ...] = ()  # https only
    colour: str | None = None
    material: str | None = None
    sku: str | None = None
    category: str | None = None
    source: str = ""  # where the record came from: "schema.org", "channel3", ...
    notes: tuple[str, ...] = field(default=())  # what was missing or guessed
