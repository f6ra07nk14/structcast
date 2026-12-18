"""Core instantiator logic for StructCast."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sized
from contextvars import ContextVar
from dataclasses import field
from functools import lru_cache, partial
from logging import getLogger
from pathlib import Path
from time import monotonic
from types import GenericAlias
from typing import TYPE_CHECKING, Annotated, Any, Optional, Union, cast

from pydantic import (
    BaseModel,
    Field,
    FilePath,
    SerializationInfo,
    SerializeAsAny,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    field_validator,
    model_serializer,
    model_validator,
)

from structcast.core._traversal import object_candidate, rebuild_mapping
from structcast.core.base import Serializable
from structcast.core.constants import MAX_RECURSION_DEPTH, MAX_RECURSION_TIME
from structcast.core.exceptions import InstantiationError
from structcast.utils.base import import_from_address, split_attribute, unroll_call, validate_attribute
from structcast.utils.dataclasses import dataclass

logger = getLogger(__name__)


@dataclass(frozen=True)
class PatternResult:
    """Result of pattern matching."""

    patterns: list["BasePattern"] = field(default_factory=list)
    """The list of patterns applied."""

    runs: list[Any] = field(default_factory=list)
    """The list of instantiated objects."""

    depth: int = 0
    """Current recursion depth for security checks."""

    deadline: float = field(default_factory=lambda: monotonic() + MAX_RECURSION_TIME)
    """Absolute monotonic deadline shared by nested patterns."""


class BasePattern(Serializable, ABC):
    """Base class for pattern matching."""

    @abstractmethod
    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Build the objects from the pattern.

        Args:
            result (PatternResult | None): The current pattern result.

        Returns:
            PatternResult: The updated pattern result.
        """


_patterns: list[type[BasePattern]] = []


def register_pattern(ptn: type[BasePattern]) -> None:
    """Register a pattern after earlier custom patterns and before built-in patterns."""
    _patterns.append(ptn)


def _check_deadline(deadline: float) -> None:
    if monotonic() > deadline:
        raise InstantiationError(f"Maximum recursion time exceeded: {MAX_RECURSION_TIME} seconds")


def validate_pattern_result(
    res: Optional[PatternResult],
) -> tuple[type[PatternResult], list[BasePattern], list[Any], int, float]:
    """Validate pattern result and extract components.

    Returns:
        Tuple of (result_type, patterns, runs, depth, deadline)
    """
    if res is None:
        return PatternResult, [], [], 0, monotonic() + MAX_RECURSION_TIME
    if res.depth >= MAX_RECURSION_DEPTH:
        raise InstantiationError(f"Maximum recursion depth exceeded: {MAX_RECURSION_DEPTH}")
    _check_deadline(res.deadline)
    return type(res), res.patterns, res.runs, res.depth, res.deadline


class AddressPattern(BasePattern):
    """Pattern for matching addresses."""

    address: str = Field(alias="_addr_", min_length=1)
    """The address to import."""

    file: Optional[FilePath] = Field(None, alias="_file_")
    """Optional path to the module file."""

    @model_validator(mode="before")
    @classmethod
    def _validate_raw(cls, raw: Any) -> Any:
        """Validate the object data."""
        if isinstance(raw, AddressPattern):
            return raw
        if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str) and raw[0] == "_addr_":
            if len(raw) == 2:
                return {"_addr_": raw[1]}
            address, file = TypeAdapter(tuple[str, Optional[FilePath]]).validate_python(raw[1:])
            return {"_addr_": address, "_file_": file}
        return raw

    @model_serializer()
    def _serialize_model(self) -> Any:
        """Serialize the model."""
        return ["_addr_", self.address, self.file] if self.file else ["_addr_", self.address]

    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Build the objects from the pattern."""
        res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
        run = import_from_address(self.address, module_file=self.file)
        return res_t(patterns=ptns + [self], runs=runs + [run], depth=depth, deadline=deadline)


def _get_attr(_addr_: Any, attributes: tuple[str, ...], patterns: Optional[list[BasePattern]] = None) -> Any:
    obj = _addr_
    for index, attr in enumerate(attributes):
        try:
            obj = getattr(obj, attr)
        except AttributeError as err:
            location = f"object of type {type(obj).__name__}"
            if index:
                location = (
                    f'intermediate {location} while accessing "{".".join(attributes)}" '
                    f"on object of type {type(_addr_).__name__}"
                )
            context = f" built from previous patterns: {patterns}" if patterns is not None else ""
            raise InstantiationError(f'Attribute "{attr}" not found in {location}{context}') from err
    return obj


class AttributePattern(BasePattern):
    """Pattern for accessing attributes."""

    attribute: str = Field(alias="_attr_", min_length=1)
    """The attribute to access."""

    @field_validator("attribute", mode="after")
    @classmethod
    def _validate_attribute(cls, attribute: str) -> str:
        """Validate the attribute name."""
        validate_attribute(attribute)
        return attribute

    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Build the objects from the pattern."""
        res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
        attributes = cast(tuple[str, ...], split_attribute(self.attribute))
        if runs:
            runs, last = runs[:-1], runs[-1]
            obj = _get_attr(last, attributes, ptns)
        else:
            obj = partial(_get_attr, attributes=attributes)
        return res_t(patterns=ptns + [self], runs=runs + [obj], depth=depth, deadline=deadline)


def _copy_arguments(value: Any) -> Any:
    # A completed copy records its height so deeper aliases cannot bypass the limit.
    memo: dict[int, Optional[tuple[Any, int]]] = {}

    def visit(raw: Any, depth: int) -> tuple[Any, int]:
        if depth >= MAX_RECURSION_DEPTH:
            raise ValueError(f"Maximum recursion depth exceeded: {MAX_RECURSION_DEPTH}")
        if type(raw) not in (dict, list, tuple):
            return raw, 0
        key = id(raw)
        if key in memo:
            cached = memo[key]
            if cached is None:
                raise ValueError("Circular reference in pattern arguments")
            if depth + cached[1] >= MAX_RECURSION_DEPTH:
                raise ValueError(f"Maximum recursion depth exceeded: {MAX_RECURSION_DEPTH}")
            return cached
        memo[key] = None
        height = 0

        def child(item: Any) -> Any:
            nonlocal height
            copied, levels = visit(item, depth + 1)
            height = max(height, levels + 1)
            return copied

        copied = {k: child(v) for k, v in raw.items()} if type(raw) is dict else type(raw)(child(v) for v in raw)
        memo[key] = copied, height
        return copied, height

    return visit(value, 0)[0]


class CallPattern(BasePattern):
    """Pattern for calling callables."""

    call: Any = Field(alias="_call_")
    """The call arguments."""

    _isolate = field_validator("call", mode="before")(_copy_arguments)

    @model_validator(mode="before")
    @classmethod
    def _validate_raw(cls, raw: Any) -> Any:
        """Validate the call data."""
        if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str) and raw[0] == "_call_":
            return {"_call_": raw[1:]}
        if isinstance(raw, str):
            if raw == "_call_":
                return {"_call_": {}}
            raise ValueError(f"Invalid call pattern: {raw}")
        return raw

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Serialize the model."""
        res = handler(self)
        if isinstance(self.call, (dict, Mapping)):
            return res if self.call else "_call_"
        if isinstance(self.call, (list, tuple)):
            return ["_call_", *res["_call_"]] if self.call else "_call_"
        return res

    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Build the objects from the pattern."""
        res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
        if not runs:
            raise InstantiationError("No object to call.")
        runs, last = runs[:-1], runs[-1]
        if callable(last):
            run = unroll_call(instantiate(self.call, __depth__=depth + 1, __deadline__=deadline), call=last)
            return res_t(patterns=ptns + [self], runs=runs + [run], depth=depth, deadline=deadline)
        msg = f"Object of type {type(last).__name__} built from previous patterns is not callable: {ptns}"
        raise InstantiationError(msg)


class BindPattern(BasePattern):
    """Pattern for partially calling callables."""

    bind: Any = Field(alias="_bind_", min_length=1)
    """The binding arguments."""

    @field_validator("bind", mode="before")
    @classmethod
    def _validate_bind(cls, value: Any) -> Any:
        if not isinstance(value, Sized):
            raise ValueError("Binding arguments must have a length.")
        return _copy_arguments(value)

    @model_validator(mode="before")
    @classmethod
    def _validate_raw(cls, raw: Any) -> Any:
        """Validate the call data."""
        if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str) and raw[0] == "_bind_":
            return {"_bind_": raw[1:]}
        return raw

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Serialize the model."""
        res = handler(self)
        if isinstance(self.bind, (list, tuple)):
            return ["_bind_", *res["_bind_"]]
        return res

    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Build the objects from the pattern."""
        res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
        if not runs:
            raise InstantiationError("No object to bind.")
        runs, last = runs[:-1], runs[-1]
        if callable(last):
            param = instantiate(self.bind, __depth__=depth + 1, __deadline__=deadline)
            if isinstance(param, (dict, Mapping)):
                run = partial(last, **param)
            elif isinstance(param, (list, tuple)):
                run = partial(last, *param)
            else:
                run = partial(last, param)
            return res_t(patterns=ptns + [self], runs=runs + [run], depth=depth, deadline=deadline)
        msg = f"Object of type {type(last).__name__} built from previous patterns is not callable: {ptns}"
        raise InstantiationError(msg)


_PATTERNS_SERIALIZER = TypeAdapter(tuple[SerializeAsAny[BasePattern], ...])


# Each dynamic adapter starts a new validation traversal, outside Pydantic's recursion guard.
_chain_depth = ContextVar("chain_depth", default=0)


@lru_cache(maxsize=1)
def _pattern_adapter(registered: tuple[type[BasePattern], ...]) -> TypeAdapter[tuple[BasePattern, ...]]:
    choices = (*registered, AddressPattern, AttributePattern, CallPattern, BindPattern, ObjectPattern)
    step = cast(Any, Annotated)[cast(Any, Union)[choices], Field(union_mode="left_to_right")]
    return TypeAdapter(GenericAlias(tuple, (step, ...)))


class ObjectPattern(BasePattern):
    """Pattern for creating objects."""

    patterns: tuple[BasePattern, ...] = Field(alias="_obj_", min_length=1)
    """Validated steps in execution order."""

    @model_validator(mode="before")
    @classmethod
    def _validate_raw(cls, raw: Any) -> Any:
        """Validate the object data."""
        if isinstance(raw, ObjectPattern):
            return raw
        if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str) and raw[0] == "_obj_":
            return {"_obj_": raw[1:]}
        return raw

    @field_validator("patterns", mode="before")
    @classmethod
    def _validate_patterns(cls, value: Any) -> tuple[BasePattern, ...]:
        depth = _chain_depth.get()
        if depth >= MAX_RECURSION_DEPTH:
            raise ValueError(f"Maximum recursion depth exceeded: {MAX_RECURSION_DEPTH}")
        token = _chain_depth.set(depth + 1)
        try:
            return _pattern_adapter(tuple(_patterns)).validate_python(value)
        finally:
            _chain_depth.reset(token)

    @model_serializer(mode="plain")
    def _serialize_model(self, info: SerializationInfo) -> list[Any]:
        """Serialize the model."""
        return [
            "_obj_",
            *_PATTERNS_SERIALIZER.dump_python(
                self.patterns,
                mode="json" if info.mode_is_json() else "python",
                by_alias=info.by_alias,
                exclude_unset=info.exclude_unset,
                exclude_defaults=info.exclude_defaults,
                exclude_none=info.exclude_none,
                round_trip=info.round_trip,
                context=info.context,
            ),
        ]

    def build(self, result: Optional[PatternResult] = None) -> PatternResult:
        """Run the pattern chain and append its single result to the outer results."""
        res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
        chain_result = res_t(depth=depth + 1, deadline=deadline)
        for ptn in self.patterns:
            chain_result = ptn.build(chain_result)
        if len(chain_result.runs) == 1:
            return res_t(patterns=ptns + [self], runs=runs + chain_result.runs, depth=depth, deadline=deadline)
        raise InstantiationError(
            f"ObjectPattern did not result in a single object (got {chain_result.runs}): {chain_result.patterns}"
        )


def instantiate(cfg: Any, *, __depth__: int = 0, __deadline__: Optional[float] = None) -> Any:
    """Instantiate an object from a configuration.

    Args:
        cfg (Any): The configuration to instantiate from.
        __depth__ (int): Internal recursion depth counter. DO NOT set manually.
        __deadline__ (float | None): Internal absolute monotonic deadline. DO NOT set manually.

    Returns:
        Any: The instantiated object.

    Raises:
        ValidationError: If an explicit object pattern is malformed.
        InstantiationError: If traversal exceeds a depth or time limit or the chain cannot produce one result.
    """
    deadline = monotonic() + MAX_RECURSION_TIME if __deadline__ is None else __deadline__

    def _instantiate(raw: Any, dep: int) -> Any:
        if dep >= MAX_RECURSION_DEPTH:
            raise InstantiationError(f"Maximum recursion depth exceeded: {MAX_RECURSION_DEPTH}")
        _check_deadline(deadline)
        if isinstance(raw, (int, float, bool, bytes, Path, type(None))):
            return raw
        if isinstance(raw, ObjectPattern) or object_candidate(raw):
            pattern = ObjectPattern.model_validate(raw)
            return pattern.build(PatternResult(depth=dep, deadline=deadline)).runs[0]
        if isinstance(raw, (str, BaseModel)):
            return raw
        dep += 1
        if isinstance(raw, Mapping):
            return rebuild_mapping(raw, {k: _instantiate(v, dep) for k, v in raw.items()})
        if isinstance(raw, (list, tuple)):
            return type(raw)(_instantiate(v, dep) for v in raw)
        logger.warning(f"Unrecognized configuration type ({type(raw).__name__}). Returning as is.")
        return raw

    result = _instantiate(cfg, __depth__)
    _check_deadline(deadline)
    return result


__all__ = [
    "AddressPattern",
    "AttributePattern",
    "BasePattern",
    "BindPattern",
    "CallPattern",
    "ObjectPattern",
    "PatternResult",
    "instantiate",
    "register_pattern",
    "validate_pattern_result",
]


if not TYPE_CHECKING:
    import sys

    from structcast.utils.lazy_import import LazySelectedImporter

    sys.modules[__name__] = LazySelectedImporter(__name__, globals())
