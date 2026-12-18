"""Utilities to import modules and classes.

The implementation is based on the following:
    - [lazy-imports](https://github.com/telekom/lazy-imports/tree/main).
    - [optuna](https://github.com/optuna/optuna/tree/master)
"""

from importlib import import_module
import sys
from types import ModuleType, TracebackType
from typing import TYPE_CHECKING, Any, Optional, SupportsIndex, cast

DEFAULT_ALLOWED_DUNDERS: frozenset[str] = frozenset(
    {
        "__cached__",
        "__annotations__",
        "__doc__",
        "__name__",
        "__file__",
        "__path__",
        "__version__",
        "__all__",
        "__spec__",
        "__loader__",
        "__package__",
    }
)
"""Default dunder attributes to allow during instantiation."""


def get_default_dir(module_globals: dict[str, Any]) -> list[str]:
    """Get the default allowed members for a module based on its globals."""
    res = [n for n in DEFAULT_ALLOWED_DUNDERS if n in module_globals]
    if "__all__" in module_globals:
        res += [n for n in module_globals["__all__"] if n not in res]
    return res


_READ_ONLY = frozenset({"__all__", "__class__", "__dict__", "_allowed", "_directory", "_sources"})


def _lazy_sources(exports: tuple[str, ...], structure: dict[str, list[str]]) -> dict[str, tuple[str, bool]]:
    sources: dict[str, tuple[str, bool]] = {}
    public = set(exports)
    for module, members in structure.items():
        for name, is_member in [(module, False), *((member, True) for member in members)]:
            source = (module, is_member)
            if name in public and sources.setdefault(name, source) != source:
                raise ImportError(f"Conflicting lazy sources for {name}")
    return sources


class LazySelectedImporter(ModuleType):
    """Expose selected module globals and resolve deferred exports on demand."""

    def __new__(
        cls,
        module_name: str,
        module_globals: dict[str, Any],
        imported_structure: Optional[dict[str, list[str]]] = None,
    ) -> "LazySelectedImporter":
        """Reuse the registered proxy even when reload redefines its class."""
        existing = sys.modules.get(module_name)
        if existing is not None and (type(existing).__module__, type(existing).__qualname__) == (
            cls.__module__,
            cls.__qualname__,
        ):
            ModuleType.__setattr__(existing, "__class__", cls)
            return cast("LazySelectedImporter", existing)
        return super().__new__(cls)

    def __init__(
        self,
        module_name: str,
        module_globals: dict[str, Any],
        imported_structure: Optional[dict[str, list[str]]] = None,
    ) -> None:
        """Validate all public sources before replacing the namespace."""
        exports = tuple(module_globals.get("__all__", ()))
        if _READ_ONLY.intersection(exports):
            raise ImportError(f"Reserved export in {module_name}")
        sources = _lazy_sources(exports, imported_structure or {})
        directory = tuple(dict.fromkeys(get_default_dir(module_globals)))
        namespace = ModuleType.__getattribute__(self, "__dict__") or {}
        values = {name: module_globals[name] for name in directory if name in module_globals}
        # reload executes in a snapshot that may still contain cached lazy values.
        for name in sources.keys() & values.keys():
            if name not in namespace.get("_sources", {}) or values[name] is not namespace.get(name):
                raise ImportError(f"Conflicting sources for {name}")
            del values[name]
        missing = set(exports).difference(values, sources)
        if missing:
            raise ImportError(f"Missing exports in {module_name}: {', '.join(sorted(missing))}")
        if "__all__" in values:
            values["__all__"] = exports
        namespace.clear()
        super().__init__(module_name)
        namespace = ModuleType.__getattribute__(self, "__dict__")
        namespace.update(values, _allowed=frozenset(directory), _directory=directory, _sources=sources)

    def __dir__(self) -> tuple[str, ...]:
        """Include unresolved exports without importing them."""
        return ModuleType.__getattribute__(self, "_directory")

    def __getattribute__(self, item: str) -> Any:
        """Resolve only visible names and expose a shallow namespace snapshot."""
        namespace = ModuleType.__getattribute__(self, "__dict__")
        if item in namespace["_allowed"]:
            if item in namespace:
                return namespace[item]
            if item in namespace["_sources"]:
                module, is_member = namespace["_sources"][item]
                loaded = import_module(f".{module}", namespace["__name__"])
                value = getattr(loaded, item) if is_member else loaded
                namespace[item] = value
                return value
        elif item == "__dict__":
            return {key: namespace[key] for key in namespace["_directory"] if key in namespace}
        elif item in ("__dir__", "__reduce__", "__reduce_ex__"):
            return ModuleType.__getattribute__(self, item)
        raise AttributeError(f'Module "{namespace.get("__name__")}" has no attribute "{item}".')

    def __setattr__(self, name: str, value: Any) -> None:
        """Allow replacements except for protected state."""
        if name in _READ_ONLY:
            raise AttributeError(f"{name} is read-only")
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        """Allow deletion of ordinary exports."""
        if name in _READ_ONLY:
            raise AttributeError(f"{name} is read-only")
        super().__delattr__(name)

    def __reduce__(self) -> Any:
        """Reject serialization like a native module."""
        raise TypeError("Cannot pickle a module")

    def __reduce_ex__(self, protocol: SupportsIndex) -> Any:
        """Reject serialization like a native module."""
        raise TypeError("Cannot pickle a module")


class LazyModuleImporter(ModuleType):
    """Module wrapper for lazy import.

    This class wraps the specified modules and lazily imports them only when accessed.
    Otherwise, `import optuna` is slowed down by importing all submodules and
    dependencies even if not required.
    Within this project's usage, importlib override this module's attribute on the first
    access and the imported submodule is directly accessed from the second access.
    """

    def __init__(self, module_name: str) -> None:
        """Initialize a lazy module importer."""
        super().__init__(module_name)
        self._module: Optional[ModuleType] = None

    def _load(self) -> ModuleType:
        """Load the module.

        Returns:
            The module.
        """
        if self._module is None:
            self._module = import_module(self.__name__)
            self.__dict__.update(self._module.__dict__)
        return self._module

    def __getattr__(self, item: str) -> Any:
        """Get an attribute.

        Args:
            item: Name of the attribute.

        Returns:
            The attribute.
        """
        return getattr(self._load(), item)


class _DeferredImportExceptionContextManager:
    """Context manager to defer exceptions from imports.

    Catches :exc:`ImportError` and :exc:`SyntaxError`.
    If any exception is caught, this class raises an :exc:`ImportError` when being checked.

    """

    def __init__(self) -> None:
        """Initialize a deferred import exception context manager."""
        self._deferred: Optional[tuple[Exception, str]] = None

    def __enter__(self) -> "_DeferredImportExceptionContextManager":
        """Enter the context manager.

        Returns:
            Itself.
        """
        return self

    def __exit__(
        self,
        exc_type: Optional[type[Exception]],
        exc_value: Optional[Exception],
        traceback: Optional[TracebackType],
    ) -> Optional[bool]:
        """Exit the context manager."""
        if isinstance(exc_value, ImportError):
            message = (
                f"Tried to import '{exc_value.name}' but failed. Please make sure that the package is "
                f"installed correctly to use this feature. Actual error: {exc_value}."
            )
        elif isinstance(exc_value, SyntaxError):
            message = (
                f"Tried to import a package but failed due to a syntax error in {exc_value.filename}. "
                f"Please make sure that the Python version is correct to use this feature. "
                f"Actual error: {exc_value}."
            )
        else:
            return None
        self._deferred = (exc_value, message)
        return True

    @property
    def is_successful(self) -> bool:
        """Return whether the context manager has caught any exceptions.

        Returns:
            :obj:`True` if no exceptions are caught, :obj:`False` otherwise.

        """
        return self._deferred is None

    def check(self) -> None:
        """Check whether the context manger has caught any exceptions.

        Raises:
            ImportError: If any exceptions are caught.
        """
        if self._deferred is not None:
            exc_value, message = self._deferred
            raise ImportError(message) from exc_value


def try_import() -> _DeferredImportExceptionContextManager:
    """Create a context manager that can wrap imports of optional packages to defer exceptions.

    Returns:
        Deferred import context manager.
    """
    return _DeferredImportExceptionContextManager()


__all__ = ["DEFAULT_ALLOWED_DUNDERS", "LazyModuleImporter", "LazySelectedImporter", "get_default_dir", "try_import"]


if not TYPE_CHECKING:
    sys.modules[__name__] = LazySelectedImporter(__name__, globals())
