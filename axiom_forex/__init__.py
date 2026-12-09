"""AXIOM-FOREX attach-only LIVE workstation.

Importing the package is inert: it does not load the optional MetaTrader5 module,
inspect a terminal, read credentials, mutate local data, or submit an order.
"""

from __future__ import annotations

__version__ = "0.3.0"

__all__ = ["__version__"]
