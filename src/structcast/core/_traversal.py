"""Container rules shared by configuration traversals."""

from collections import defaultdict
from collections.abc import Mapping
from typing import Any


def rebuild_mapping(original: Mapping[Any, Any], values: dict[Any, Any]) -> Any:
    """Preserve the source mapping type, including a defaultdict's factory."""
    cls: type[Any] = type(original)
    if cls is dict:
        return values
    if isinstance(original, defaultdict):
        return type(original)(original.default_factory, values)
    return cls(values)


def object_candidate(raw: Any) -> bool:
    """Recognize explicit object declarations without validating ordinary data."""
    if isinstance(raw, (list, tuple)):
        return bool(raw) and isinstance(raw[0], str) and raw[0] == "_obj_"
    return isinstance(raw, Mapping) and "_obj_" in raw
