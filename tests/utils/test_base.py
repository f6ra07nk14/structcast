"""Tests for base utility functions."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from io import StringIO
import json
import math
import os
from pathlib import Path
from typing import Any, ClassVar
import uuid

import pytest
from ruamel.yaml import YAML
from ruamel.yaml.constructor import ConstructorError, SafeConstructor
from ruamel.yaml.representer import RepresenterError, SafeRepresenter

import structcast.utils.base as base_module
from structcast.utils.base import (
    SecurityError,
    SecuritySettings,
    check_elements,
    configure_security,
    dump_yaml,
    dump_yaml_to_string,
    find_path,
    get_security_settings,
    import_from_address,
    load_yaml,
    load_yaml_from_stream,
    load_yaml_from_string,
    register_dir,
    resolve_path,
    unregister_dir,
    validate_attribute,
)
from tests.utils import configure_security_context, temporary_registered_dir


@dataclass
class YAMLTestClass:
    """Test class for YAML constructor testing."""

    name: str
    value: int

    @classmethod
    def from_yaml(cls, constructor: Any, node: Any) -> "YAMLTestClass":
        """Construct from YAML node."""
        mapping = constructor.construct_mapping(node, deep=True)
        return cls(name=mapping["name"], value=mapping["value"])


@dataclass
class YAMLDumpDefaultTagClass:
    """Test class dumped with default YAML tag behavior."""

    value: str


@dataclass
class YAMLDumpCustomTagClass:
    """Test class dumped with custom yaml_tag behavior."""

    value: str
    yaml_tag: ClassVar[str] = "!custom.yaml.tag"


@dataclass
class YAMLDumpCustomToYamlClass:
    """Test class dumped with custom to_yaml representer."""

    value: str

    @staticmethod
    def to_yaml(representer: Any, data: Any) -> Any:
        """Serialize object to custom scalar."""
        return representer.represent_scalar("!custom.scalar", data.value)


class TestCheckElements:
    """Test check_elements function."""

    def test_none_returns_empty_list(self) -> None:
        """Test that None returns an empty list."""
        assert check_elements(None) == []

    def test_single_string_returns_list(self) -> None:
        """Test that a single string returns a list with that string."""
        assert check_elements("abc") == ["abc"]

    def test_tuple_returns_list(self) -> None:
        """Test that a tuple returns a list."""
        assert check_elements(("abc", "def")) == ["abc", "def"]

    def test_set_returns_list(self) -> None:
        """Test that a set returns a list."""
        result = check_elements({"abc", "def"})
        assert isinstance(result, list)
        assert len(result) == 2
        assert "abc" in result
        assert "def" in result

    def test_list_returns_same_list(self) -> None:
        """Test that a list returns the same list."""
        elements = ["abc", "def"]
        assert check_elements(elements) == elements

    def test_single_element_returns_list(self) -> None:
        """Test that a single element returns a list with that element."""
        assert check_elements(42) == [42]


class TestRegisterDir:
    """Test register_dir and unregister_dir functionality."""

    def test_register_dir_with_string_path(self, tmp_path: Path) -> None:
        """Test registering a directory using string path."""
        test_dir = tmp_path / "test_dir"
        test_dir.mkdir()
        # Should convert string to Path internally
        register_dir(str(test_dir))
        unregister_dir(test_dir)

    def test_register_nonexistent_directory(self, tmp_path: Path) -> None:
        """Test registering a non-existent directory raises ValueError."""
        with pytest.raises(ValueError, match="not a valid directory"):
            register_dir(tmp_path / "nonexistent")

    def test_register_file_as_directory(self, tmp_path: Path) -> None:
        """Test registering a file instead of directory raises ValueError."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("test")
        with pytest.raises(ValueError, match="not a valid directory"):
            register_dir(test_file)

    def test_register_already_registered_directory(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Test registering an already registered directory logs warning."""
        test_dir = tmp_path / "test_dir"
        test_dir.mkdir()
        register_dir(test_dir)
        register_dir(test_dir)  # Should log warning
        assert "already registered" in caplog.text.lower()
        unregister_dir(test_dir)

    def test_unregister_dir_with_string_path(self, tmp_path: Path) -> None:
        """Test unregistering a directory using string path."""
        test_dir = tmp_path / "test_dir"
        test_dir.mkdir()
        register_dir(test_dir)
        # Should convert string to Path internally
        unregister_dir(str(test_dir))

    def test_unregister_nonexistent_directory(self, tmp_path: Path) -> None:
        """Test unregistering a non-existent directory raises ValueError."""
        with pytest.raises(ValueError, match="not a valid directory"):
            unregister_dir(tmp_path / "nonexistent")

    def test_unregister_not_registered_directory(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Test unregistering a non-registered directory logs warning."""
        test_dir = tmp_path / "test_dir"
        test_dir.mkdir()
        unregister_dir(test_dir)  # Should log warning
        assert "not registered" in caplog.text.lower()


class TestFindPath:
    """Test find_path functionality."""

    def test_find_path_tmp_path(self, tmp_path: Path) -> None:
        """Test find_path with Path object."""
        assert find_path(tmp_path) == tmp_path.resolve()

    def test_find_path_with_string_path(self, tmp_path: Path) -> None:
        """Test find_path with string path."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("test")
        assert find_path(str(test_file)) == test_file.resolve()

    def test_find_path_nonexistent_file(self, tmp_path: Path) -> None:
        """Test find_path with non-existent file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError, match="does not exist"):
            find_path(tmp_path / "nonexistent.txt")

    def test_find_path_with_relative_path_in_registered_dir(self, tmp_path: Path) -> None:
        """Test find_path finds relative paths in registered directories."""
        test_file = tmp_path / "test.txt"
        test_file.write_text("test")
        with temporary_registered_dir(tmp_path):
            assert find_path("test.txt").name == "test.txt"

    def test_find_path_with_hidden_directory(self, tmp_path: Path) -> None:
        """Test find_path resolves paths inside hidden directories."""
        hidden_dir = tmp_path / ".hidden"
        hidden_dir.mkdir()
        test_file = hidden_dir / "test.txt"
        test_file.write_text("test")
        assert find_path(test_file) == test_file.resolve()

    def test_find_path_outside_working_directory(self, tmp_path: Path) -> None:
        """Test find_path resolves paths outside the working directory."""
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        test_file = outside_dir / "test.txt"
        test_file.write_text("test")
        assert find_path(test_file) == test_file.resolve()


class TestImportFromAddress:
    """Test import_from_address function and its edge cases."""

    def test_import_builtin_class(self) -> None:
        """Test importing a built-in class."""
        assert import_from_address("dict") is dict

    def test_import_from_module(self) -> None:
        """Test importing from a module."""
        assert import_from_address("json.dumps") is json.dumps

    def test_import_with_default_module(self) -> None:
        """Test importing from a default module."""
        result = import_from_address("sqrt", default_module=math)
        assert result is math.sqrt

    def test_import_nonexistent_target(self) -> None:
        """Test importing non-existent target raises ImportError."""
        with pytest.raises(ImportError, match="not found"):
            import_from_address("nonexistent_function_xyz")

    def test_import_with_module_spec_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test import when module spec is None."""

        def mock_spec(*args: Any, **kwargs: Any) -> None:
            return None

        test_file = tmp_path / "test_module.py"
        test_file.write_text("value = 42")
        monkeypatch.setitem(import_from_address.__globals__, "spec_from_file_location", mock_spec)
        with pytest.raises(ImportError, match="Cannot load module"):
            import_from_address("value", module_file=test_file)


class TestLoadYaml:
    """Test load_yaml function."""

    def test_load_yaml_from_file(self) -> None:
        """Test loading yaml from a file."""
        # Use a file in the current directory (allowed by security settings)
        test_file = Path(f"test_temp_{uuid.uuid4()}.yml")
        try:
            test_file.write_text("key: value\nlist:\n  - item1\n  - item2\n")
            result = load_yaml(test_file)
            assert result == {"key": "value", "list": ["item1", "item2"]}
        finally:
            if test_file.exists():
                test_file.unlink()

    def test_load_yaml_basic(self, tmp_path: Path) -> None:
        """Test loading a basic YAML file."""
        with temporary_registered_dir(tmp_path):
            yaml_file = tmp_path / "test.yaml"
            yaml_file.write_text("key: value\nlist:\n  - item1\n  - item2\n")
            result = load_yaml(yaml_file)
            assert result == {"key": "value", "list": ["item1", "item2"]}

    def test_load_yaml_with_string_path(self, tmp_path: Path) -> None:
        """Test loading YAML with string path."""
        with temporary_registered_dir(tmp_path):
            yaml_file = tmp_path / "test.yaml"
            yaml_file.write_text("test: 123")
            result = load_yaml(str(yaml_file))
            assert result == {"test": 123}

    def test_load_yaml_nonexistent_file(self, tmp_path: Path) -> None:
        """Test loading non-existent YAML file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            load_yaml(tmp_path / "nonexistent.yaml")

    def test_load_yaml_complex_types(self, tmp_path: Path) -> None:
        """Test loading YAML with various data types."""
        with temporary_registered_dir(tmp_path):
            yaml_file = tmp_path / "complex.yaml"
            yaml_content = """\
string: hello
integer: 42
float: 3.14
boolean: true
null_value: null
nested:
  key1: value1
  key2: value2
array:
  - 1
  - 2
  - 3
"""
            yaml_file.write_text(yaml_content)
            result = load_yaml(yaml_file)
            assert result["string"] == "hello"
            assert result["integer"] == 42
            assert result["float"] == 3.14
            assert result["boolean"] is True
            assert result["null_value"] is None
            assert result["nested"]["key1"] == "value1"
            assert result["array"] == [1, 2, 3]


class TestLoadYamlFromString:
    """Test load_yaml_from_string function."""

    def test_load_yaml_from_string(self) -> None:
        """Test loading yaml from a string."""
        result = load_yaml_from_string("key: value\nlist:\n  - item1\n  - item2\n")
        assert result == {"key": "value", "list": ["item1", "item2"]}

    def test_load_empty_yaml_string(self) -> None:
        """Test loading an empty yaml string."""
        assert load_yaml_from_string("") is None


class TestDumpYaml:
    """Test dump_yaml function."""

    def test_dump_yaml_to_file_in_working_directory(self) -> None:
        """Test dumping yaml to a file in the current working directory."""
        data = {"key": "value", "list": ["item1", "item2"]}
        test_file = Path(f"test_dump_temp_{uuid.uuid4()}.yml")
        try:
            dump_yaml(data, test_file)
            result = load_yaml(test_file)
            assert result == data
        finally:
            if test_file.exists():
                test_file.unlink()

    def test_dump_yaml_to_file(self, tmp_path: Path) -> None:
        """Test dumping YAML to a file."""
        yaml_file = tmp_path / "output.yaml"
        data = {"key": "value", "number": 42, "list": [1, 2, 3]}
        with temporary_registered_dir(tmp_path):
            dump_yaml(data, yaml_file)
            assert load_yaml(yaml_file) == data

    def test_dump_yaml_creates_new_file(self, tmp_path: Path) -> None:
        """Test dumping to a path that does not exist yet creates the file instead of raising."""
        yaml_file = tmp_path / "new_output.yaml"
        data = {"key": "value"}
        dump_yaml(data, yaml_file)
        assert load_yaml(yaml_file) == data

    def test_dump_yaml_overwrites_existing_file_found_in_registered_dir(self, tmp_path: Path) -> None:
        """Test a relative path targeting an existing file keeps resolving through registered directories."""
        yaml_file = tmp_path / "existing.yaml"
        yaml_file.write_text("old: data\n")
        with temporary_registered_dir(tmp_path):
            dump_yaml({"new": "data"}, "existing.yaml")
        assert load_yaml(yaml_file) == {"new": "data"}

    def test_dump_yaml_to_stream(self) -> None:
        """Test dumping YAML to a stream."""
        stream = StringIO()
        dump_yaml({"test": "data"}, stream)
        content = stream.getvalue()
        assert "test" in content
        assert "data" in content

    def test_dump_yaml_with_nested_structures(self, tmp_path: Path) -> None:
        """Test dumping YAML with nested data structures."""
        yaml_file = tmp_path / "nested.yaml"
        data = {"nested": {"deep": {"value": 123}}, "list_of_dicts": [{"a": 1}, {"b": 2}]}
        with temporary_registered_dir(tmp_path):
            dump_yaml(data, yaml_file)
            assert load_yaml(yaml_file) == data

    def test_dump_yaml_with_various_types(self, tmp_path: Path) -> None:
        """Test dumping YAML with various data types."""
        yaml_file = tmp_path / "types.yaml"
        data = {
            "string": "hello",
            "int": 42,
            "float": 3.14,
            "bool": True,
            "none": None,
            "bytes": b"bytes",
            "date": date(2024, 1, 1),
            "datetime": datetime(2024, 1, 1, 12, 0, 0),
        }
        with temporary_registered_dir(tmp_path):
            dump_yaml(data, yaml_file)
            loaded = load_yaml(yaml_file)
            # Basic types should match
            assert loaded["string"] == data["string"]
            assert loaded["int"] == data["int"]
            assert loaded["bool"] == data["bool"]

    def test_dump_yaml_custom_object_uses_default_tag(self) -> None:
        """Test dump_yaml uses default module/class YAML tag for object types."""
        test_module = "tests.utils.test_base"
        stream = StringIO()
        dump_yaml({"obj": YAMLDumpDefaultTagClass("value")}, stream)
        assert f"!{test_module}.YAMLDumpDefaultTagClass" in stream.getvalue()

    def test_dump_yaml_custom_object_uses_yaml_tag_attribute(self) -> None:
        """Test dump_yaml uses yaml_tag when class defines it."""
        stream = StringIO()
        dump_yaml({"obj": YAMLDumpCustomTagClass("value")}, stream)
        assert "!custom.yaml.tag" in stream.getvalue()

    def test_dump_yaml_custom_object_uses_to_yaml_method(self) -> None:
        """Test dump_yaml uses class to_yaml method when provided."""
        stream = StringIO()
        dump_yaml({"obj": YAMLDumpCustomToYamlClass("serialized")}, stream)
        content = stream.getvalue()
        assert "!custom.scalar" in content
        assert "serialized" in content


class TestDumpYamlToString:
    """Test dump_yaml_to_string function."""

    def test_dump_yaml_to_string(self) -> None:
        """Test dumping yaml to a string."""
        data = {"key": "value", "list": ["item1", "item2"]}
        result = dump_yaml_to_string(data)
        assert isinstance(result, str)
        assert "key: value" in result
        assert "list:" in result
        assert "item1" in result
        assert "item2" in result

    def test_dump_empty_dict_to_string(self) -> None:
        """Test dumping an empty dict to a string."""
        result = dump_yaml_to_string({})
        assert isinstance(result, str)
        assert result.strip() == "{}"

    def test_dump_simple_value_to_string(self) -> None:
        """Test dumping a simple value to a string."""
        result = dump_yaml_to_string("simple_value")
        assert isinstance(result, str)
        assert "simple_value" in result


class TestSecurityBlocking:
    """Test that dangerous dunder targets are blocked by default."""

    def test_block_import_builtin(self) -> None:
        """Test that __import__ builtin is blocked."""
        with pytest.raises(SecurityError, match="__import__"):
            import_from_address("__import__")


class TestSecurityAllowedImports:
    """Test that safe imports still work."""

    def test_allow_safe_builtins(self) -> None:
        """Test that safe builtins like int, str, list are allowed."""
        assert import_from_address("int") is int
        assert import_from_address("str") is str
        assert import_from_address("list") is list
        assert import_from_address("dict") is dict


class TestFileLoadingSecurity:
    """Test security improvements for file loading."""

    def test_block_non_python_files(self, tmp_path: Path) -> None:
        """Test that non-.py files are blocked."""
        txt_file = tmp_path / "test.txt"
        txt_file.write_text("print('hello')")
        with pytest.raises(SecurityError, match="Module file must be a .py file"):
            import_from_address("test", module_file=txt_file)

    def test_resolve_absolute_paths(self, tmp_path: Path) -> None:
        """Test that paths are resolved to absolute paths."""
        py_file = tmp_path / "test_module.py"
        py_file.write_text("value = 42")
        assert import_from_address("value", module_file=py_file) == 42


class TestPathResolutionErrors:
    """Test error handling in path resolution."""

    def test_resolve_path_with_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test resolve_path handles OSError gracefully."""
        test_path = tmp_path / "test"
        test_path.mkdir()

        def mock_resolve(self: Path, *args: Any, **kwargs: Any) -> None:
            raise OSError("Mock error")

        monkeypatch.setattr(Path, "resolve", mock_resolve)
        assert resolve_path(test_path) is None
        assert "Failed to resolve path" in caplog.text

    def test_resolve_path_with_runtime_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test resolve_path handles RuntimeError gracefully."""
        test_path = tmp_path / "test"
        test_path.mkdir()

        # Mock resolve to raise RuntimeError
        def mock_resolve(self: Path, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("Mock error")

        monkeypatch.setattr(Path, "resolve", mock_resolve)
        assert resolve_path(test_path) is None
        assert "Failed to resolve path" in caplog.text


def test_configure_security_with_keyword_arguments() -> None:
    """Test configure_security applies individual keyword arguments to the global settings."""
    configure_security(
        dangerous_dunders={"__custom_dunder__"},
        ascii_check=False,
        protected_member_check=False,
        private_member_check=False,
    )
    res = get_security_settings()
    assert res.dangerous_dunders == {"__custom_dunder__"}
    assert not res.ascii_check
    assert not res.protected_member_check
    assert not res.private_member_check
    configure_security()


def test_configure_security_with_settings_object() -> None:
    """Test configure_security applies a whole SecuritySettings object, the other way to configure globally."""
    settings = SecuritySettings(dangerous_dunders={"__other_dunder__"}, private_member_check=False)
    configure_security(settings)
    res = get_security_settings()
    assert res.dangerous_dunders == {"__other_dunder__"}
    assert res.ascii_check
    assert res.protected_member_check
    assert not res.private_member_check
    configure_security()


def test_yaml_manager_load_representer_with_string_address() -> None:
    """Test load_representer string-address path builds the expected tag."""
    address = "tests.utils.test_base.YAMLDumpDefaultTagClass"
    manager = base_module.dump_yaml.__globals__["_YamlManager"]()
    manager.load_representer({address})
    stream = StringIO()
    manager.instance.dump(YAMLDumpDefaultTagClass("value"), stream)
    assert f"!{address}" in stream.getvalue()


class TestValidateAttributeEdgeCases:
    """Test validate_attribute edge cases."""

    def test_validate_attribute_with_non_identifier_after_strip(self) -> None:
        """Test attribute that looks valid but isn't an identifier."""
        with pytest.raises(SecurityError, match="Numeric index access"):
            validate_attribute("123")  # Starts with digit - interpreted as numeric index

    def test_validate_attribute_with_non_ascii_when_disabled(self) -> None:
        """Test non-ASCII attributes when check is disabled."""
        # Should not raise when ascii_check is False
        validate_attribute("café", ascii_check=False)

    def test_validate_attribute_protected_when_disabled(self) -> None:
        """Test protected member access when check is disabled."""
        # Should not raise when protected_member_check is False
        validate_attribute("_protected", protected_member_check=False)

    def test_validate_attribute_private_when_disabled(self) -> None:
        """Test private member access when check is disabled."""
        # Should not raise when private_member_check is False
        validate_attribute("__private", private_member_check=False)


class TestYamlAddressConstructor:
    """Test that "!<address>" tags are resolved on demand, without registering the class first."""

    def test_round_trip_uses_from_yaml_without_configuration(self, tmp_path: Path) -> None:
        """Test a dumped object is reconstructed from its address tag with zero configuration."""
        yaml_file = tmp_path / "round_trip.yaml"
        dump_yaml({"obj": YAMLTestClass(name="test_name", value=42)}, yaml_file)
        result = load_yaml(yaml_file)
        assert isinstance(result["obj"], YAMLTestClass)
        assert result["obj"].name == "test_name"
        assert result["obj"].value == 42

    def test_round_trip_without_from_yaml_uses_default_construction(self) -> None:
        """Test a class without from_yaml is reconstructed through the default object constructor."""
        stream = StringIO()
        dump_yaml({"obj": YAMLDumpDefaultTagClass("value")}, stream)
        result = load_yaml_from_stream(stream.getvalue())
        assert result["obj"] == YAMLDumpDefaultTagClass("value")

    def test_unknown_address_raises_import_error(self) -> None:
        """Test a tag whose address cannot be imported fails loudly instead of being ignored."""
        with pytest.raises(ImportError):
            load_yaml_from_stream("obj: !no.such.module.Cls {}\n")

    def test_registration_does_not_leak_into_foreign_yaml_instances(self) -> None:
        """Test address resolution stays inside structcast, since ruamel registers multi-constructors per class."""
        load_yaml_from_stream("obj: 1\n")  # default instance: registers on structcast's own loader
        load_yaml_from_stream("obj: 2\n", instance=YAML(typ="safe", pure=True))  # caller-provided instance
        with pytest.raises(ConstructorError):
            YAML(typ="safe", pure=True).load("obj: !os.system {}\n")

    def test_caller_provided_instance_resolves_address_tags(self) -> None:
        """Test a caller-provided instance gains address resolution without polluting the constructor class."""
        instance = YAML(typ="safe", pure=True)
        stream = "obj: !tests.utils.test_base.YAMLDumpDefaultTagClass {value: v}\n"
        result = load_yaml_from_stream(stream, instance=instance)
        assert result["obj"] == YAMLDumpDefaultTagClass("v")


class TestImportTargetValidation:
    """Test that import_from_address validates the target, treating the module path as trusted input."""

    def test_module_path_is_trusted(self) -> None:
        """Test module paths are not checked against an allowlist or blocklist, since configuration is trusted input."""
        assert import_from_address("os.system") is os.system

    def test_module_path_with_underscore_part_is_allowed(self) -> None:
        """Test protected/private checks do not apply to module path parts."""
        assert import_from_address("concurrent.futures._base.Future") is Future

    def test_dangerous_dunder_target_is_blocked(self) -> None:
        """Test dangerous dunders remain blocked, as they escape the imported object."""
        with pytest.raises(SecurityError, match="__import__"):
            import_from_address("builtins.__import__")

    def test_protected_target_is_blocked_by_default(self) -> None:
        """Test the target is an attribute access, so protected members stay blocked unless opted out."""
        with pytest.raises(SecurityError, match="Protected member"):
            import_from_address("os._exit")
        target = import_from_address("os._exit", protected_member_check=False)
        assert target is os._exit

    def test_protected_target_follows_global_settings(self) -> None:
        """Test target validation honours the globally configured checks, not just the keyword arguments."""
        with configure_security_context(protected_member_check=False):
            assert import_from_address("os._exit") is os._exit

    @pytest.mark.parametrize(
        ("address", "match"),
        [("__class__.x", "Dangerous dunder"), ("1bad.x", "Invalid module path"), ("a-b.x", "Invalid module path")],
    )
    def test_unsafe_module_path_is_rejected_before_import(
        self, address: str, match: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test unsafe module paths fail before importing, since importing executes module code."""

        def fail_import(name: str) -> None:
            raise AssertionError(f"Imported {name!r}")

        monkeypatch.setitem(import_from_address.__globals__, "import_module", fail_import)
        with pytest.raises(SecurityError, match=match):
            import_from_address(address)


@pytest.mark.parametrize("parallel", [False, True], ids=["reentrant", "parallel"])
def test_overlapping_yaml_loads_keep_both_documents(parallel: bool) -> None:
    """Finish a second load while the first parser is reading its stream."""

    class NestedRead(StringIO):
        def read(self, size: Any = -1) -> str:
            if self.tell() == 0:
                return super().read(3)
            if self.tell() == 3:
                if parallel:
                    inner = pool.submit(load_yaml_from_string, "inner: 2").result(timeout=5)
                else:
                    inner = load_yaml_from_string("inner: 2")
                assert inner == {"inner": 2}
            return super().read(size)

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert load_yaml_from_stream(NestedRead("outer: 1")) == {"outer": 1}


def test_default_yaml_recovers_after_dump_failure() -> None:
    """A failed dump must not silently empty the next document."""
    with pytest.raises(RepresenterError):
        dump_yaml_to_string(range(2))
    assert load_yaml_from_string(dump_yaml_to_string({"valid": True})) == {"valid": True}


def test_default_yaml_is_released_after_each_operation() -> None:
    """Sequential operations reuse the default instance only if each one releases it, even after a failure."""
    lock = load_yaml_from_string.__globals__["_yaml_lock"]
    load_yaml_from_string("a: 1")
    assert not lock.locked()
    with pytest.raises(RepresenterError):
        dump_yaml_to_string(range(2))
    assert not lock.locked()


def test_supplied_yaml_keeps_caller_registrations() -> None:
    """A supplied instance is caller-managed, so its own tags and "!" resolver win over structcast's defaults."""

    class Point:
        def __init__(self, value: int) -> None:
            self.value = value

    # Register on subclasses: ruamel registers on the class, which would leak into every safe instance.
    class Representer(SafeRepresenter):
        pass

    class Constructor(SafeConstructor):
        pass

    Constructor.add_multi_constructor("!", lambda constructor, suffix, node: ("caller", suffix))
    instance = YAML(typ="safe", pure=True)
    instance.Representer, instance.Constructor = Representer, Constructor
    instance.register_class(Point)
    output = StringIO()
    dump_yaml(Point(1), output, instance=instance)
    assert output.getvalue().startswith("!Point ")
    assert load_yaml_from_stream("!os.getcwd {}", instance=instance) == ("caller", "os.getcwd")


def test_yaml_representer_stays_on_supplied_instance() -> None:
    """Existing and future safe dumpers must not inherit a custom representer."""

    @dataclass
    class LocalRecord:
        value: int

    existing = YAML(typ="safe", pure=True)
    supplied = YAML(typ="safe", pure=True)
    record = LocalRecord(1)
    dump_yaml(record, StringIO(), instance=supplied)
    output = StringIO()
    supplied.dump(record, output)
    assert "LocalRecord" in output.getvalue()
    for other in (existing, YAML(typ="safe", pure=True)):
        with pytest.raises(RepresenterError):
            other.dump(record, StringIO())


def test_yaml_finds_custom_objects_after_a_cycle() -> None:
    """A back reference must not prevent registration of later siblings."""
    data: list[Any] = []
    data.extend([data, YAMLDumpDefaultTagClass("after")])
    restored = load_yaml_from_string(dump_yaml_to_string(data))
    assert restored[0] is restored
    assert restored[1] == data[1]


def test_failed_yaml_dump_preserves_destination(tmp_path: Path) -> None:
    """Failed serialization leaves the original file and no temporary output."""
    target = tmp_path / "config.yaml"
    target.write_text("original")
    with pytest.raises(RepresenterError):
        dump_yaml(range(2), target)
    assert target.read_text() == "original"
    assert list(tmp_path.iterdir()) == [target]


def test_yaml_pathlike_replaces_symlink_target(tmp_path: Path) -> None:
    """Custom paths follow links and retain destination permissions."""
    target = tmp_path / "config.yaml"
    target.touch()
    target.chmod(0o640)
    link = tmp_path / "link.yaml"
    link.symlink_to(target)

    class OutputPath(os.PathLike[str]):
        def __fspath__(self) -> str:
            return str(link)

    dump_yaml({"updated": True}, OutputPath())
    assert link.is_symlink()
    assert load_yaml(target) == {"updated": True}
    assert target.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("use_settings", [True, False])
def test_security_settings_isolate_dunder_sets(use_settings: bool) -> None:
    """Neither input nor returned sets can change the active policy."""
    blocked = {"__blocked__"}
    with configure_security_context():
        if use_settings:
            configure_security(SecuritySettings(dangerous_dunders=blocked))
        else:
            configure_security(dangerous_dunders=blocked)
        blocked.clear()
        get_security_settings().dangerous_dunders.clear()
        assert get_security_settings().dangerous_dunders == {"__blocked__"}


def test_attribute_path_preserves_escaped_keys() -> None:
    """Quoted keys keep trailing quotes, backslashes and numeric text."""
    parts = ("root", 2, "2", "a.b\\c'\"", "end\"'")
    assert base_module.split_attribute(base_module.convert_parts_to_string(parts)) == parts


def test_attribute_path_rejects_trailing_newline() -> None:
    """Validation must consume the entire path."""
    with pytest.raises(ValueError, match="Invalid attribute path"):
        base_module.split_attribute("root.value\n")


def test_find_path_prefers_local_then_first_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Local files override registered directories in registration order."""
    monkeypatch.chdir(tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"
    for directory in (first, second):
        directory.mkdir()
        (directory / "config.yaml").touch()
    with temporary_registered_dir(first), temporary_registered_dir(second):
        assert find_path("config.yaml") == first / "config.yaml"
        Path("config.yaml").touch()
        assert find_path("config.yaml") == tmp_path / "config.yaml"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Named pipes require os.mkfifo")
def test_yaml_does_not_replace_fifo(tmp_path: Path) -> None:
    """An atomic file replacement must never destroy a named pipe."""
    target = tmp_path / "pipe"
    os.mkfifo(target)
    with pytest.raises(OSError, match="regular file"):
        dump_yaml({"x": 1}, target)
    assert target.is_fifo()
