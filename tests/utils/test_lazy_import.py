"""Tests for lazy import utilities."""

from copy import copy, deepcopy
import importlib
from pathlib import Path
import pickle
import subprocess
import sys
from types import ModuleType
from typing import Any, Callable

import pytest

from structcast.utils.lazy_import import (
    LazyModuleImporter,
    LazySelectedImporter,
    get_default_dir,
    try_import,
)


class TestGetDefaultDir:
    """Tests for get_default_dir."""

    def test_returns_allowed_dunders_and_all_members(self) -> None:
        """It collects existing dunders and exports from __all__."""
        result = get_default_dir({"__name__": "sample", "__doc__": "module doc", "__all__": ["A", "B", "A"]})
        assert "__name__" in result
        assert "__doc__" in result
        assert "A" in result
        assert "B" in result
        assert result.count("A") == 2

    def test_ignores_missing_dunders(self) -> None:
        """It does not add dunders that are not present in globals."""
        assert get_default_dir({"__all__": []}) == ["__all__"]


class TestLazyModuleImporter:
    """Tests for LazyModuleImporter."""

    def test_loads_module_on_first_attribute_access(self) -> None:
        """It imports wrapped module only when attribute is requested."""
        importer = LazyModuleImporter("math")
        assert importer._module is None
        assert importer.sqrt(16) == 4
        assert importer._module is not None
        assert importer.__dict__["__name__"] == "math"


class TestLazySelectedImporter:
    """Tests for LazySelectedImporter."""

    def test_accesses_extra_attributes_and_dict(self) -> None:
        """It returns values from extra globals and custom __dict__."""
        module_globals = {
            "__name__": "fake_pkg",
            "__file__": "/tmp/fake_pkg/__init__.py",
            "__all__": ["CONST"],
            "CONST": 42,
        }
        importer = LazySelectedImporter("fake_pkg", module_globals)
        assert importer.CONST == 42
        assert importer.__dict__["CONST"] == 42

    def test_raises_for_missing_attribute(self) -> None:
        """It raises AttributeError for unknown names."""
        with pytest.raises(AttributeError, match='has no attribute "missing"'):
            _ = LazySelectedImporter("fake_pkg", {"__name__": "fake_pkg", "__all__": []}).missing

    def test_lazy_loads_submodule_and_symbol(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """It loads a configured submodule and symbol on demand."""
        package_dir = tmp_path / "lazy_pkg"
        package_dir.mkdir()
        (package_dir / "__init__.py").write_text("__all__ = ['lazy_mod', 'Foo']\n")
        (package_dir / "lazy_mod.py").write_text("class Foo:\n    value = 7\n\nSENTINEL = 99\n")
        monkeypatch.syspath_prepend(str(tmp_path))
        imported_pkg = importlib.import_module("lazy_pkg")
        assert isinstance(imported_pkg, ModuleType)
        module_globals: dict[str, Any] = {
            "__name__": "lazy_pkg",
            "__all__": ["lazy_mod", "Foo"],
            "__file__": str(package_dir / "__init__.py"),
        }
        importer = LazySelectedImporter("lazy_pkg", module_globals, imported_structure={"lazy_mod": ["Foo"]})
        loaded_module = importer.lazy_mod
        loaded_class = importer.Foo
        assert isinstance(loaded_module, ModuleType)
        assert loaded_module.SENTINEL == 99
        assert loaded_class.value == 7

    def test_dir_and_reduce_rejects_serialization(self) -> None:
        """Expose directory entries and reject serialization like a native module."""
        module_globals = {"__name__": "fake_pkg", "__file__": "/tmp/fake_pkg/__init__.py", "__all__": ["Foo"]}
        importer = LazySelectedImporter("fake_pkg", module_globals, imported_structure={"sub": ["Foo"]})
        assert "Foo" in importer.__dir__()
        with pytest.raises(TypeError):
            LazySelectedImporter.__reduce__(importer)


class TestTryImport:
    """Tests for try_import context manager."""

    def test_successful_context(self) -> None:
        """It is successful and check does not raise when no errors happen."""
        with try_import() as deferred:
            _ = 1 + 1
        assert deferred.is_successful
        deferred.check()

    def test_defers_import_error(self) -> None:
        """It captures ImportError and raises a deferred ImportError on check."""
        with try_import() as deferred:
            raise ImportError("boom", name="missing_pkg")
        assert not deferred.is_successful
        with pytest.raises(ImportError, match="missing_pkg"):
            deferred.check()

    def test_defers_syntax_error(self) -> None:
        """It captures SyntaxError and raises a deferred ImportError on check."""
        with try_import() as deferred:
            raise SyntaxError("invalid syntax", ("bad_file.py", 1, 1, "x"))
        assert not deferred.is_successful
        with pytest.raises(ImportError, match="syntax error"):
            deferred.check()

    def test_does_not_swallow_other_exceptions(self) -> None:
        """It should propagate non-import related exceptions."""
        with pytest.raises(ValueError, match="other failure"):
            with try_import():
                raise ValueError("other failure")


def test_selected_snapshot_and_directory_do_not_resolve_exports() -> None:
    """Keep hidden globals and unresolved values out of namespace snapshots."""
    values = {"__name__": "sample", "__all__": ["later", "items", "later"], "items": [], "hidden": 1}
    module = LazySelectedImporter("sample", values, {"missing": ["later"]})
    snapshot = vars(module)
    assert dir(module) == ["__all__", "__name__", "items", "later"]
    assert set(snapshot) == {"__name__", "__all__", "items"}
    assert not hasattr(module, "hidden")
    assert snapshot.pop("items") is module.items
    assert module.items is values["items"]


def test_selected_missing_exports_are_reported_together() -> None:
    """Distinguish missing sources from an explicit None binding."""
    values = {"__name__": "sample", "__all__": ["first", "empty", "last"], "empty": None}
    with pytest.raises(ImportError) as error:
        LazySelectedImporter("sample", values)
    message = str(error.value)
    assert "first" in message
    assert "last" in message
    assert "empty" not in message


@pytest.mark.parametrize(
    ("bindings", "sources"),
    [
        ({}, {"left": ["Value"], "right": ["Value"]}),
        ({}, {"Value": [], "right": ["Value"]}),
        ({"Value": None}, {"right": ["Value"]}),
    ],
)
def test_selected_conflicting_public_sources(bindings: dict[str, Any], sources: dict[str, list[str]]) -> None:
    """Reject ambiguous exports before trying to import either source."""
    with pytest.raises(ImportError, match="Value"):
        LazySelectedImporter("sample", {"__name__": "sample", "__all__": ["Value"], **bindings}, sources)


def test_selected_deletion_only_restores_lazy_bindings() -> None:
    """Accept repeated sources and ignore conflicts over hidden names."""
    values = {"__name__": "collections", "__all__": ["Mapping", "ordinary"], "ordinary": None}
    sources = {"abc": ["Mapping", "Mapping", "hidden"], "other": ["hidden"]}
    module = LazySelectedImporter("collections", values, sources)
    before = vars(module)
    mapping = module.Mapping
    assert "Mapping" not in before
    assert vars(module)["Mapping"] is mapping
    assert not hasattr(module, "abc")
    module.Mapping = module.ordinary
    assert module.Mapping is None
    del module.Mapping
    del module.ordinary
    assert module.Mapping is mapping
    assert not hasattr(module, "ordinary")


@pytest.mark.parametrize("name", ["__all__", "__dict__", "__class__"])
def test_selected_protected_attributes(name: str) -> None:
    """Preserve the declared export order and protect module protocol attributes."""
    module = LazySelectedImporter("sample", {"__name__": "sample", "__all__": ["z", "a"], "z": 1, "a": 2})
    with pytest.raises(AttributeError):
        setattr(module, name, ())
    with pytest.raises(AttributeError):
        delattr(module, name)
    assert module.__all__ == ("z", "a")


def test_selected_native_import_and_reload_in_fresh_process() -> None:
    """Preserve module references and refresh exports even across importer self-reload."""
    script = """
import importlib
import sys
from structcast.utils import lazy_import
from structcast.utils.lazy_import import LazySelectedImporter

modules = [lazy_import] + [importlib.import_module("structcast." + name) for name in (
    "core.base", "core.instantiator", "core.specifier", "core.template",
    "utils.base", "utils.dataclasses", "utils.types",
)]
for module in modules:
    name = module.__name__
    parent, _, child = name.rpartition(".")
    assert isinstance(module, LazySelectedImporter)
    assert importlib.reload(module) is module
    assert type(module) is lazy_import.LazySelectedImporter
    assert sys.modules[name] is getattr(sys.modules[parent], child) is module
    assert module.__spec__.name == name
    assert module.__loader__ is module.__spec__.loader
    assert module.__package__ == parent
    namespace = {}
    exec(f"from {name} import *", namespace)
    assert namespace.keys() - {"__builtins__"} == set(module.__all__)
assert LazySelectedImporter is not lazy_import.LazySelectedImporter
"""
    subprocess.run([sys.executable, "-c", script], check=True)


@pytest.mark.parametrize("transform", [copy, deepcopy, pickle.dumps])
def test_selected_copy_and_pickle_raise_type_error(transform: Callable[[Any], Any]) -> None:
    """Reject copying and pickling through the standard library protocols."""
    module = LazySelectedImporter("sample", {"__name__": "sample", "__all__": []})
    with pytest.raises(TypeError):
        transform(module)


def test_selected_internal_state_is_not_a_module_attribute() -> None:
    """Expose only __all__ names and module protocol attributes, never the importer's own bookkeeping."""
    module = LazySelectedImporter("sample", {"__name__": "sample", "__all__": ["a"], "a": 1})
    for name in ("_sources", "_allowed", "_directory"):
        assert not hasattr(module, name), name


@pytest.mark.parametrize("name", ["_sources", "__class__"])
def test_selected_rejects_reserved_export(name: str) -> None:
    """Refuse exports that would shadow protected importer state."""
    with pytest.raises(ImportError, match="Reserved export"):
        LazySelectedImporter("sample", {"__name__": "sample", "__all__": [name], name: 1})


def test_selected_reload_refreshes_cached_lazy_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop cached lazy values on reload, but reject a reload that rebinds a lazy export."""
    package_dir = tmp_path / "reload_pkg"
    package_dir.mkdir()
    init = package_dir / "__init__.py"
    body = (
        "import sys\n"
        "from structcast.utils.lazy_import import LazySelectedImporter\n"
        "__all__ = ['Foo']\n"
        "sys.modules[__name__] = LazySelectedImporter(__name__, globals(), {'sub': ['Foo']})\n"
    )
    init.write_text(body)
    (package_dir / "sub.py").write_text("class Foo:\n    pass\n")
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        package = importlib.import_module("reload_pkg")
        stale = package.Foo
        importlib.reload(sys.modules["reload_pkg.sub"])
        assert importlib.reload(package) is package
        assert package.Foo is not stale
        assert package.Foo is sys.modules["reload_pkg.sub"].Foo
        init.write_text(body.replace("__all__", "Foo = None\n__all__"))
        with pytest.raises(ImportError, match="Conflicting sources for Foo"):
            importlib.reload(package)
    finally:
        sys.modules.pop("reload_pkg", None)
        sys.modules.pop("reload_pkg.sub", None)
