"""Generic provider loading: built-ins, entry points and dotted paths."""

from __future__ import annotations

import importlib
import importlib.metadata
from typing import Any, Callable, Mapping


def load_provider(
    category: str,
    name: str,
    options: dict[str, Any],
    builtins: Mapping[str, Callable[[dict[str, Any]], Any]],
) -> Any:
    """Instantiate a provider for a category.

    Resolution order:
    1. Built-in registry.
    2. Python entry point in group ``mydive.<category>`` matching ``name``.
    3. Dotted path ``package.module:ClassName`` (or ``module.ClassName`` fallback
       is intentionally NOT supported to keep the syntax explicit).
    """
    factory = builtins.get(name)
    if factory is not None:
        return factory(options)

    try:
        eps = importlib.metadata.entry_points(group=f"mydive.{category}", name=name)
    except TypeError:  # pragma: no cover - very old importlib.metadata API
        eps = []
    for ep in eps:
        obj = ep.load()
        return obj(options)

    if ":" in name:
        module_name, _, attr = name.partition(":")
        module = importlib.import_module(module_name)
        obj = getattr(module, attr)
        return obj(options)

    available = ", ".join(sorted(builtins)) or "(none)"
    raise ValueError(
        f"Unknown {category} provider '{name}'. Built-ins: {available}. "
        f"Use 'package.module:ClassName' or an entry point to add a custom one."
    )
