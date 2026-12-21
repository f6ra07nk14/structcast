"""Module for specification conversion and resolver registration."""

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from copy import copy, deepcopy
from enum import Enum
from functools import partial
from logging import getLogger
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Any, Callable, ClassVar, Optional, Union

from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)
from typing_extensions import Self

from structcast.core._traversal import object_candidate, rebuild_mapping
from structcast.core.base import Serializable
from structcast.core.constants import MAX_RECURSION_DEPTH, MAX_RECURSION_TIME, SPEC_FORMAT, SPEC_SOURCE
from structcast.core.exceptions import SpecError
from structcast.core.instantiator import ObjectPattern, PatternResult
from structcast.utils.base import (
    SecurityError,
    convert_part_to_string,
    convert_parts_to_string,
    split_attribute,
    unroll_call,
    validate_attribute,
)
from structcast.utils.dataclasses import dataclass

logger = getLogger(__name__)


class ReturnType(Enum):
    """Enumeration of return types for specification access."""

    REFERENCE = "reference"
    """Return a reference to the original data."""

    SHALLOW_COPY = "shallow_copy"
    """Return a shallow copy of the data."""

    DEEP_COPY = "deep_copy"
    """Return a deep copy of the data."""


@dataclass
class SpecSettings:
    """Settings for specification conversion and accessors."""

    support_basemodel: bool = True
    """Whether to support BaseModel access."""

    support_attribute: bool = True
    """Whether to support attribute access on objects."""

    support_object_pattern: bool = True
    """Whether to support object pattern matching for construction."""

    raise_error: bool = False
    """Whether to raise an error when access fails."""

    return_type: ReturnType = ReturnType.REFERENCE
    """The default return type for access operations."""


_spec_settings = SpecSettings()
"""Global specification settings instance."""

_resolvers: dict[str, tuple[str, Callable[[str], Any]]] = {}
"""Registered resolvers for specification conversion."""

_accessers: list[tuple[type, Callable[[Any, Union[str, int]], tuple[bool, Any]]]] = []
"""Registered accessers for data access."""


def register_resolver(name: str, resolver: Callable[[str], Any], ignore: bool = False) -> str:
    """Register a resolver for specification conversion.

    Args:
        name (str): The name of the resolver.
        resolver (Callable[[str], Any]): The resolver function that takes a string and returns a resolved value.
        ignore (bool, optional): Whether to ignore if the resolver name is already registered. Defaults to False.

    Returns:
        str: The specification identifier for the registered resolver.

    Raises:
        ValueError: If the resolver name is already registered and ignore is False.
    """
    if name in _resolvers:
        if ignore:
            return _resolvers[name][0]
        raise ValueError(f"Resolver '{name}' is already registered.")
    spec_id = SPEC_FORMAT.format(resolver=name)
    _resolvers[name] = spec_id, resolver
    return spec_id


def register_accesser(data_type: type, accesser: Callable[[Any, Union[str, int]], tuple[bool, Any]]) -> None:
    """Register an accesser for data access.

    Args:
        data_type (type): The type of data the accesser can handle.
        accesser (Callable[[Any, Union[str, int]], tuple[bool, Any]]): The accesser function that takes an instance
            and an index, and returns a tuple of success (bool) and value (Any).
    """
    _accessers.append((data_type, accesser))


def configure_spec(
    settings: Optional[SpecSettings] = None,
    *,
    support_basemodel: Optional[bool] = None,
    support_attribute: Optional[bool] = None,
    support_object_pattern: Optional[bool] = None,
    raise_error: Optional[bool] = None,
    return_type: Optional[ReturnType] = None,
) -> None:
    """Configure global specification settings.

    Args:
        settings (SpecSettings | None): An instance of SpecSettings to use for configuration.
            If provided, individual keyword arguments will be ignored.
            If None, individual keyword arguments will be used for configuration.
        support_basemodel (bool | None, optional): Whether to support BaseModel access.
            If None, the setting is not changed.
        support_attribute (bool | None, optional): Whether to support attribute access on objects.
            If None, the setting is not changed.
        support_object_pattern (bool | None, optional): Whether to support object pattern matching for construction.
            If None, the setting is not changed.
        raise_error (bool | None, optional): Whether to raise an error when access fails.
            If None, the setting is not changed.
        return_type (ReturnType | None, optional): The default return type for access operations.
            If None, the setting is not changed.
    """
    if settings is None:
        kwargs: dict[str, Any] = {}
        if support_basemodel is not None:
            kwargs["support_basemodel"] = support_basemodel
        if support_attribute is not None:
            kwargs["support_attribute"] = support_attribute
        if support_object_pattern is not None:
            kwargs["support_object_pattern"] = support_object_pattern
        if raise_error is not None:
            kwargs["raise_error"] = raise_error
        if return_type is not None:
            kwargs["return_type"] = return_type
        settings = SpecSettings(**kwargs)
    _spec_settings.support_basemodel = settings.support_basemodel
    _spec_settings.support_attribute = settings.support_attribute
    _spec_settings.support_object_pattern = settings.support_object_pattern
    _spec_settings.raise_error = settings.raise_error
    _spec_settings.return_type = settings.return_type


@dataclass(frozen=True)
class SpecIntermediate:
    """Intermediate representation of a specification."""

    identifier: str
    """The specification identifier."""

    value: Any
    """The resolved value."""

    @classmethod
    def convert_spec(cls, raw: Optional[Union[str, int, float, bool, bytes]]) -> Self:
        """Convert a raw specification into a structured format.

        Args:
            raw (str | int | float | bool | bytes | None): The raw specification input.

        Returns:
            SpecIntermediate: The specification identifier and its resolved value.
        """
        if not isinstance(raw, str):
            return cls(identifier=SPEC_CONSTANT, value=raw)
        if not raw:
            return cls(identifier=SPEC_SOURCE, value=())
        if ":" in raw:
            lowered = raw.lower()
            for spec_name, (spec_id, resolver) in _resolvers.items():
                prefix = f"{spec_name}:"
                if lowered.startswith(prefix):
                    return cls(identifier=spec_id, value=resolver(raw[len(prefix) :].strip()))
        try:
            return cls(identifier=SPEC_SOURCE, value=split_attribute(raw))
        except ValueError as e:
            raise SpecError(f"Invalid specification format: {raw}") from e


SPEC_CONSTANT = register_resolver("constant", lambda x: x)
SPEC_SKIP: str = register_resolver("skip", lambda _: SPEC_SKIP)
SPEC_PLACEHOLDER = register_resolver("placeholder", lambda x: SpecIntermediate.convert_spec(x or "skip:"))


def _check_limits(depth: int, deadline: float) -> None:
    if depth >= MAX_RECURSION_DEPTH:
        raise SpecError("Maximum recursion depth exceeded.")
    if monotonic() > deadline:
        raise SpecError("Maximum recursion time exceeded.")


def convert_spec(cfg: Any, *, __depth__: int = 0, __deadline__: Optional[float] = None) -> Any:
    """Convert a structured specification input into a resolved format.

    Args:
        cfg (Any): The structured specification input.
        __depth__ (int, optional): The current recursion depth. Used internally for recursion control.
        __deadline__ (float | None, optional): The absolute monotonic deadline.
            Used internally for recursion control.

    Returns:
        Any: The resolved specification.

    Raises:
        SpecError: If the specification type is unsupported.
    """
    deadline = monotonic() + MAX_RECURSION_TIME if __deadline__ is None else __deadline__

    def _convert(raw: Any, dep: int) -> Any:
        _check_limits(dep, deadline)
        if isinstance(raw, (str, int, float, bool, bytes)) or raw is None:
            return SpecIntermediate.convert_spec(raw)
        dep += 1
        if isinstance(raw, Mapping):
            return rebuild_mapping(raw, {k: _convert(v, dep) for k, v in raw.items()})
        if isinstance(raw, (list, tuple)):
            return type(raw)(_convert(v, dep) for v in raw)
        raise SpecError(f"Unsupported specification type: {type(raw)}")

    result = _convert(cfg, __depth__)
    _check_limits(__depth__, deadline)
    return result


def _return_ref(data: Any) -> Any:
    return data


def _return_shallow(data: Any) -> Any:
    return data.model_copy(deep=False) if isinstance(data, BaseModel) else copy(data)


def _return_deep(data: Any) -> Any:
    return data.model_copy(deep=True) if isinstance(data, BaseModel) else deepcopy(data)


__return_mapping: dict[ReturnType, Callable[[Any], Any]] = {
    ReturnType.REFERENCE: _return_ref,
    ReturnType.SHALLOW_COPY: _return_shallow,
    ReturnType.DEEP_COPY: _return_deep,
}


def _return_value(data: Any, *, return_type: ReturnType) -> Any:
    return data if data is None else __return_mapping[return_type](data)


def _access_default(
    data: Any,
    source: Sequence[Union[int, str]],
    return_type: ReturnType,
    accessers: Sequence[tuple[type[Any], Callable[[Any, Union[str, int]], tuple[bool, Any]]]],
    raise_error: bool,
) -> Any:
    def missing(message: str) -> None:
        if raise_error:
            raise SpecError(message)
        logger.warning(message)

    target = data
    for index in source:
        if isinstance(target, Mapping):
            if index not in target:
                i_str, s_str = convert_part_to_string(index), convert_parts_to_string(source)
                missing(f"Key ({i_str}) not found in mapping at source ({s_str}): {data}")
                return None
            target = target[index]
        elif isinstance(target, (list, tuple)):
            if isinstance(index, int) and 0 <= index < len(target):
                target = target[index]
                continue
            i_str, s_str = convert_part_to_string(index), convert_parts_to_string(source)
            if isinstance(index, int):
                missing(f"Index ({i_str}) out of range in sequence at source ({s_str}): {data}")
            else:
                missing(f"Non-integer index ({i_str}) used for sequence at source ({s_str}): {data}")
            return None
        else:
            for data_type, accesser in accessers:
                if isinstance(target, data_type):
                    success, value = accesser(target, index)
                    if success:
                        target = value
                        break
                    t_str = data_type.__name__
                    i_str, s_str = convert_part_to_string(index), convert_parts_to_string(source)
                    logger.debug(f"Accesser for type ({t_str}) failed to access index ({i_str}) at source ({s_str}).")
            else:
                s_str = convert_parts_to_string(source)
                missing(f"Cannot index into type ({type(target).__name__}) at source ({s_str}): {data}")
                return None
    return _return_value(target, return_type=return_type)


def _access_basemodel(instance: BaseModel, index: Union[str, int]) -> tuple[bool, Any]:
    if isinstance(index, str) and index in instance.model_fields_set:
        return True, instance.model_dump(include={index})[index]
    return False, None


def _access_attribute(instance: Any, index: Union[str, int]) -> tuple[bool, Any]:
    if isinstance(index, str):
        try:
            validate_attribute(index)
        except SecurityError:
            return False, None
        try:
            return True, getattr(instance, index)
        except AttributeError:
            pass
    return False, None


def access(
    data: Any,
    source: tuple[Union[int, str], ...],
    *,
    return_type: Optional[ReturnType] = None,
    support_basemodel: Optional[bool] = None,
    support_attribute: Optional[bool] = None,
    accessers: Optional[Sequence[tuple[type[Any], Callable[[Any, Union[str, int]], tuple[bool, Any]]]]] = None,
    raise_error: Optional[bool] = None,
) -> Any:
    """Access a value from data based on the provided source path.

    Args:
        data (Any): The data to access.
        source (tuple[int | str, ...]): The path to access within the data.
        return_type (ReturnType | None, optional): The type of access to use.
            Default is taken from global settings.
        support_basemodel (bool | None, optional): Whether to support BaseModel access.
            Default is taken from global settings.
        support_attribute (bool | None, optional): Whether to support attribute access on objects.
            Default is taken from global settings.
        accessers (Sequence[tuple[type, Callable[[Any, int | str], tuple[bool, Any]]]] | None, optional):
            A custom sequence of type-accesser pairs to use for accessing data.
            Each accesser is a callable that takes an instance and an index,
            and returns a tuple of success (bool) and value (Any). Default is taken from global settings.
        raise_error (bool | None, optional): Whether to raise an error when access fails.
            Default is taken from global settings.

    Returns:
        Any: The accessed value.

    Raises:
        SpecError: If access fails and raise_error is True.
        TypeError: If source is a bare string or bytes instead of a tuple of path parts.
    """
    if isinstance(source, (str, bytes)):
        raise TypeError(
            f"source must be a tuple of path parts, got {type(source).__name__!r}; "
            "tokenize it first (e.g. with convert_spec or split_attribute)"
        )
    return_type = _spec_settings.return_type if return_type is None else return_type
    accessers = _accessers if accessers is None else accessers
    support_attribute = _spec_settings.support_attribute if support_attribute is None else support_attribute
    support_basemodel = _spec_settings.support_basemodel if support_basemodel is None else support_basemodel
    if support_attribute:
        accessers = [(object, _access_attribute), *accessers]
    if support_basemodel:
        accessers = [(BaseModel, _access_basemodel), *accessers]
    raise_error = _spec_settings.raise_error if raise_error is None else raise_error
    return _access_default(data, source, return_type, accessers, raise_error)


def construct(
    data: Any,
    spec: Any,
    *,
    __depth__: int = 0,
    __deadline__: Optional[float] = None,
    return_type: Optional[ReturnType] = None,
    support_basemodel: Optional[bool] = None,
    support_attribute: Optional[bool] = None,
    support_object_pattern: Optional[bool] = None,
    accessers: Optional[Sequence[tuple[type[Any], Callable[[Any, Union[str, int]], tuple[bool, Any]]]]] = None,
    raise_error: Optional[bool] = None,
) -> Any:
    """Construct a value from data based on the structured specification.

    Args:
        data (Any): The data to construct from.
        spec (Any): The structured specification.
        __depth__: Current traversal depth.
        __deadline__: Absolute monotonic deadline shared with nested patterns.
        return_type (ReturnType | None, optional): The type of access to use.
            Default is taken from global settings.
        support_basemodel (bool | None, optional): Whether to support BaseModel access.
            Default is taken from global settings.
        support_attribute (bool | None, optional): Whether to support attribute access on objects.
            Default is taken from global settings.
        support_object_pattern (bool | None, optional): Whether to support object pattern matching for construction.
            Default is taken from global settings.
        accessers (Sequence[tuple[type, Callable[[Any, int | str], tuple[bool, Any]]]] | None, optional):
            A custom sequence of type-accesser pairs to use for accessing data.
            Each accesser is a callable that takes an instance and an index,
            and returns a tuple of success (bool) and value (Any). Default is taken from global settings.
        raise_error (bool | None, optional): Whether to raise an error when access fails.
            Default is taken from global settings.

    Returns:
        Any: The constructed value.

    Raises:
        SpecError: If access fails and raise_error is True.
    """
    deadline = monotonic() + MAX_RECURSION_TIME if __deadline__ is None else __deadline__
    use_obj_ptn = _spec_settings.support_object_pattern if support_object_pattern is None else support_object_pattern

    def _construct(sim: Any, depth: int) -> Any:
        _check_limits(depth, deadline)
        if isinstance(sim, SpecIntermediate):
            if sim.identifier != SPEC_SOURCE:
                return sim.value
            return access(
                data,
                sim.value,
                return_type=return_type,
                support_basemodel=support_basemodel,
                support_attribute=support_attribute,
                accessers=accessers,
                raise_error=raise_error,
            )
        if sim is None or isinstance(sim, (str, int, float, bool, bytes)):
            return sim
        if use_obj_ptn and (isinstance(sim, ObjectPattern) or object_candidate(sim)):
            pattern = ObjectPattern.model_validate(sim)
            return pattern.build(PatternResult(depth=depth, deadline=deadline)).runs[0]
        if isinstance(sim, Mapping):
            return rebuild_mapping(sim, {k: r for k, v in sim.items() if (r := _construct(v, depth + 1)) != SPEC_SKIP})
        if isinstance(sim, (list, tuple)):
            res_l = [r for v in sim if (r := _construct(v, depth + 1)) != SPEC_SKIP]
            return res_l if type(sim) is list else type(sim)(res_l)
        logger.warning(f"Got unsupported type ({type(sim)}) in specification construction: {sim}")
        return sim

    result = _construct(spec, __depth__)
    _check_limits(__depth__, deadline)
    return result


_ALIAS_SPEC = "_spec_"
_ALIAS_PIPE = "_pipe_"


def _casting(value: Any, *, pipe: list[Callable[[Any], Any]]) -> Any:
    if isinstance(value, str) and value == SPEC_SKIP:
        return value  # A skipped entry is removed by its container, so its own pipe must not see the sentinel.
    for call in pipe:
        value = unroll_call(value, call=call)
    return value


class WithPipe(Serializable):
    """Model wrapper that applies a pipe of casting functions after instantiation."""

    pipe: tuple[ObjectPattern, ...] = Field(default=(), alias=_ALIAS_PIPE)
    """Tuple of casting patterns applied in order after construction."""

    @field_validator("pipe", mode="before")
    @classmethod
    def _validate_pipe(cls, pipe: Any) -> Any:
        if pipe is None or (isinstance(pipe, (tuple, list)) and not pipe):
            return ()
        if isinstance(pipe, ObjectPattern) or object_candidate(pipe):
            return (pipe,)
        if isinstance(pipe, (str, bytes, Mapping)):
            raise ValueError("Expected an object pattern or sequence of patterns.")
        return pipe

    @model_validator(mode="after")
    def _validate_casting(self) -> Self:
        """Validate the constructor."""
        _ = self.casting  # Build the pipe during validation to reject non-callable steps.
        return self

    @field_serializer("pipe", mode="wrap")
    def _serialize_pipe(self, value: tuple[ObjectPattern, ...], handler: SerializerFunctionWrapHandler) -> list[Any]:
        """Serialize the pipe field."""
        res = list(handler(value))
        return res[0] if len(res) == 1 else res

    @property
    def casting(self) -> Callable[[Any], Any]:
        """Get the cached casting function that applies the pipe of casting patterns."""
        if not self.pipe:
            return _return_ref
        cached = self.__dict__.get("_casting_cache")
        if cached is not None and cached[0] is self.pipe:
            return cached[1]
        pipe: list[Callable[[Any], Any]] = []
        for ind, ptn in enumerate(self.pipe):
            inst = ptn.build().runs[0]
            if not callable(inst):
                raise SpecError(f"Invalid pipe at position {ind} is not callable: {inst}")
            pipe.append(inst)
        casting = partial(_casting, pipe=pipe)
        self.__dict__["_casting_cache"] = self.pipe, casting
        return casting


class _Spec(WithPipe, ABC):
    _source_field: ClassVar[str]

    @model_validator(mode="after")
    def _validate_constructor(self) -> Self:
        """Validate the constructor."""
        _ = self.spec  # Resolve the source during validation.
        return self

    @property
    def spec(self) -> Any:
        """Get the cached specification for construction."""
        source = getattr(self, self._source_field)
        cached = self.__dict__.get("_spec_cache")
        if cached is None or cached[0] is not source:
            cached = source, self._get_spec()
            self.__dict__["_spec_cache"] = cached
        return cached[1]

    @abstractmethod
    def _get_spec(self) -> Any:
        """Get the specification for construction."""

    @property
    def placeholder_depth(self) -> int:
        """Get the cached maximum depth of placeholders in the specification."""
        source = getattr(self, self._source_field)
        cached = self.__dict__.get("_placeholder_depth_cache")
        if cached is None or cached[0] is not source:
            cached = source, self._get_placeholder_depth()
            self.__dict__["_placeholder_depth_cache"] = cached
        return cached[1]

    def _get_placeholder_depth(self) -> int:
        """Get the maximum depth of placeholders in the specification."""
        return 0

    @abstractmethod
    def _construct(self, data: Any) -> Any:
        """Construct the immediate value before applying this spec's pipe."""

    @abstractmethod
    def _constructor(self, total_depth: int) -> Callable[[Any], Any]:
        """Get the constructor function based on the specification and total depth of placeholders."""

    def __call__(self, data: Any) -> Any:
        """Construct the value from data based on the specification.

        Args:
            data (Any): The data to construct from.

        Returns:
            Any: The constructed and casted value.
        """
        depth = self.placeholder_depth
        if not depth:
            return self.casting(self._construct(data))
        return self._constructor(depth)(data)


@dataclass
class _Constructor:
    """Deferred constructor that consumes one input per call until all placeholders are resolved.

    It is single-use and stateful: each call until completion mutates it. Afterwards every call ignores
    the new input and re-applies the pipe to the value converted from the earlier inputs.
    """

    spec: Any
    convert_spec: Callable[[Any, Any], Any]
    self_depth: int
    total_depth: int
    casting: Callable[[Any], Any]

    def __call__(self, data: Any) -> Any:
        if self.self_depth >= 0:
            self.spec = self.convert_spec(data, self.spec)
            self.self_depth -= 1
        if self.total_depth == 0:
            return self.casting(self.spec)
        self.total_depth -= 1
        return self


class RawSpec(_Spec):
    """Raw specification for constructing values from data based on a raw specification input."""

    _source_field = "raw"

    raw: Optional[Union[str, int, float, bool, bytes]] = Field("", alias=_ALIAS_SPEC)
    """The raw specification input."""

    return_type: Optional[ReturnType] = None
    """The type of access to use."""

    support_basemodel: Optional[bool] = None
    """Whether to support BaseModel."""

    support_attribute: Optional[bool] = None
    """Whether to support attribute access on objects."""

    raise_error: Optional[bool] = None
    """Whether to raise an error when picking fails."""

    support_object_pattern: Optional[bool] = None
    """Whether to support object pattern matching for construction."""

    @model_validator(mode="before")
    @classmethod
    def _validate_raw(cls, raw: Any) -> Any:
        """Validate the raw field."""
        if isinstance(raw, RawSpec):
            return raw
        return raw if isinstance(raw, (dict, Mapping)) and _ALIAS_SPEC in raw else {_ALIAS_SPEC: raw}

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Serialize the model."""
        res = handler(self)
        if isinstance(res, dict) and _ALIAS_SPEC in res:
            return res if self.has_construct_kwargs else res[_ALIAS_SPEC]
        return res

    def _get_spec(self) -> Any:
        return SpecIntermediate.convert_spec(self.raw)

    def _get_placeholder_depth(self) -> int:
        """Return the maximum placeholder depth in the specification."""
        count, spec = 0, self.spec
        while isinstance(spec, SpecIntermediate) and spec.identifier == SPEC_PLACEHOLDER:
            count += 1
            spec = spec.value
        return count

    @property
    def has_construct_kwargs(self) -> bool:
        """Check if any construction keyword arguments are set, which affects serialization behavior."""
        return (
            self.return_type is not None
            or self.support_basemodel is not None
            or self.support_attribute is not None
            or self.raise_error is not None
            or self.support_object_pattern is not None
            or bool(self.pipe)
        )

    @property
    def construct_kwargs(self) -> dict[str, Any]:
        """Get the current construction keyword arguments."""
        return {
            "return_type": self.return_type,
            "support_basemodel": self.support_basemodel,
            "support_attribute": self.support_attribute,
            "raise_error": self.raise_error,
            "support_object_pattern": self.support_object_pattern,
        }

    def _construct(self, data: Any) -> Any:
        return self._convert(data, self.spec)

    def _convert(self, data: Any, spec: Any) -> Any:
        return construct(data, spec, **self.construct_kwargs)

    def _constructor(self, total_depth: int) -> Callable[[Any], Any]:
        return _Constructor(
            spec=self.spec,
            convert_spec=self._convert,
            self_depth=self.placeholder_depth,
            total_depth=total_depth,
            casting=self.casting,
        )


class ObjectSpec(_Spec):
    """Object specification for constructing values from data based on an object pattern."""

    _source_field = "pattern"

    pattern: ObjectPattern = Field(alias=_ALIAS_SPEC)
    """The object pattern specification."""

    @model_validator(mode="before")
    @classmethod
    def _validate_pattern(cls, raw: Any) -> Any:
        """Validate the pattern field."""
        if isinstance(raw, ObjectSpec):
            return raw
        if isinstance(raw, ObjectPattern) or object_candidate(raw):
            return {_ALIAS_SPEC: raw}
        if isinstance(raw, Mapping) and _ALIAS_SPEC in raw:
            return raw
        raise ValueError("Expected an object pattern.")

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Serialize the model."""
        res = handler(self)
        if isinstance(res, dict) and _ALIAS_SPEC in res:
            return res if self.pipe else res[_ALIAS_SPEC]
        return res

    def _get_spec(self) -> Any:
        return self.pattern.model_dump()

    def _construct(self, data: Any) -> Any:
        return self.pattern.build().runs[0]

    def _constructor(self, total_depth: int) -> Callable[[Any], Any]:
        obj = self.pattern.build().runs[0]
        return _Constructor(
            spec=obj,
            total_depth=total_depth,
            casting=self.casting,
            # A negative depth skips conversion while the enclosing spec waits for more inputs.
            convert_spec=lambda _, s: s,
            self_depth=-1,
        )


class FlexSpec(_Spec):
    """Flexible specification that can handle various specification structures for constructing values from data."""

    _source_field = "structure"

    structure: Union[
        RawSpec,
        ObjectSpec,
        dict[str, Annotated[Union[RawSpec, ObjectSpec, "FlexSpec"], Field(union_mode="left_to_right")]],
        list[Annotated[Union[RawSpec, ObjectSpec, "FlexSpec"], Field(union_mode="left_to_right")]],
    ] = Field(default_factory=RawSpec, alias=_ALIAS_SPEC)
    """The specification structure."""

    @model_validator(mode="before")
    @classmethod
    def _validate_structure(cls, raw: Any) -> Any:
        """Validate the data."""
        if isinstance(raw, FlexSpec):
            return raw
        if isinstance(raw, ObjectPattern) or object_candidate(raw):
            return {_ALIAS_SPEC: ObjectSpec.model_validate(raw)}
        if isinstance(raw, Mapping) and _ALIAS_SPEC in raw:
            value = raw[_ALIAS_SPEC]
            if isinstance(value, ObjectPattern) or object_candidate(value):
                return {_ALIAS_SPEC: ObjectSpec.model_validate(raw)}
            if value is None or isinstance(value, (str, int, float, bool, bytes)):
                return {_ALIAS_SPEC: RawSpec.model_validate(raw)}
            return raw
        return {_ALIAS_SPEC: raw}

    @field_validator("structure")
    @classmethod
    def _check_wrapper(cls, value: Any) -> Any:
        # A valid wrapper already matched RawSpec or ObjectSpec in the union.
        if isinstance(value, dict) and _ALIAS_SPEC in value and _ALIAS_PIPE in value:
            raise ValueError("Invalid nested specification with pipe.")
        return value

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Serialize the model."""
        res = handler(self)
        if isinstance(res, dict) and _ALIAS_SPEC in res:
            # A list of sources can start with a literal "_obj_" path.
            values = res[_ALIAS_SPEC]
            if isinstance(self.structure, list) and isinstance(values, list) and object_candidate(values):
                values[0] = {_ALIAS_SPEC: values[0]}
            return res if self.pipe else res[_ALIAS_SPEC]
        return res

    def _get_spec(self) -> Any:
        def _get(structure: Any) -> Any:
            if isinstance(structure, dict):
                return {k: _get(v) for k, v in structure.items()}
            if isinstance(structure, list):
                return [_get(v) for v in structure]
            if isinstance(structure, (RawSpec, ObjectSpec, FlexSpec)):
                return structure.spec
            logger.debug(f"Got unsupported type ({type(structure)}) in specification structure: {structure}")
            return structure

        return _get(self.structure)

    def _get_placeholder_depth(self) -> int:
        """Return the maximum placeholder depth in the specification."""

        def _depth(structure: Any) -> int:
            if isinstance(structure, dict):
                return max((_depth(v) for v in structure.values()), default=0)
            if isinstance(structure, list):
                return max((_depth(v) for v in structure), default=0)
            if isinstance(structure, (RawSpec, ObjectSpec, FlexSpec)):
                return structure.placeholder_depth
            return 0

        return _depth(self.structure)

    def _construct(self, data: Any) -> Any:
        if isinstance(self.structure, dict):
            return {k: r for k, v in self.structure.items() if (r := v(data)) != SPEC_SKIP}
        if isinstance(self.structure, list):
            return [r for v in self.structure if (r := v(data)) != SPEC_SKIP]
        return self.structure(data)

    def _constructor(self, total_depth: int) -> Callable[[Any], Any]:
        if isinstance(self.structure, dict):
            return _Constructor(
                spec={k: v._constructor(total_depth) for k, v in self.structure.items()},
                convert_spec=lambda d, s: {k: r for k, v in s.items() if (r := v(d)) != SPEC_SKIP},
                self_depth=total_depth,
                total_depth=total_depth,
                casting=self.casting,
            )
        if isinstance(self.structure, list):
            return _Constructor(
                spec=[v._constructor(total_depth) for v in self.structure],
                convert_spec=lambda d, s: [r for v in s if (r := v(d)) != SPEC_SKIP],
                self_depth=total_depth,
                total_depth=total_depth,
                casting=self.casting,
            )
        return _Constructor(
            spec=self.structure._constructor(total_depth),
            convert_spec=lambda d, s: s(d),
            self_depth=total_depth,
            total_depth=total_depth,
            casting=self.casting,
        )


__all__ = [
    "SPEC_CONSTANT",
    "SPEC_FORMAT",
    "SPEC_PLACEHOLDER",
    "SPEC_SKIP",
    "SPEC_SOURCE",
    "FlexSpec",
    "ObjectSpec",
    "RawSpec",
    "ReturnType",
    "SpecIntermediate",
    "SpecSettings",
    "WithPipe",
    "access",
    "configure_spec",
    "construct",
    "convert_spec",
    "register_accesser",
    "register_resolver",
]


if not TYPE_CHECKING:
    import sys

    from structcast.utils.lazy_import import LazySelectedImporter

    sys.modules[__name__] = LazySelectedImporter(__name__, globals())
