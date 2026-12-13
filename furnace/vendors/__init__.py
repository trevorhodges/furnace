"""Vendor adapters. Add a vendor: subclass base.Vendor in its own module and
list it in VENDORS."""

from __future__ import annotations

from furnace.vendors.base import Vendor
from furnace.vendors.costco import Costco
from furnace.vendors.potterybarn import PotteryBarn
from furnace.vendors.westelm import WestElm

VENDORS: dict[str, type[Vendor]] = {
    cls.name: cls
    for cls in (
        Costco,
        PotteryBarn,
        WestElm,
    )
}


def get_vendor(name: str) -> Vendor:
    try:
        return VENDORS[name]()
    except KeyError:
        raise ValueError(
            f"unknown vendor {name!r}; known: {', '.join(sorted(VENDORS))}"
        ) from None


__all__ = ["VENDORS", "Vendor", "get_vendor"]
