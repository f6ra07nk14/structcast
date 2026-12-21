"""Tests for instantiation functionalities - Fixed version."""

from collections import Counter, OrderedDict
import math
from pathlib import Path
import time
from typing import Any, Callable, Optional
from unittest.mock import patch

from pydantic import Field, ValidationError
import pytest

from structcast.core.constants import MAX_RECURSION_DEPTH, MAX_RECURSION_TIME
from structcast.core.exceptions import InstantiationError
from structcast.core.instantiator import (
    AddressPattern,
    AttributePattern,
    BasePattern,
    BindPattern,
    CallPattern,
    ObjectPattern,
    PatternResult,
    instantiate,
    register_pattern,
    validate_pattern_result,
)
from structcast.utils.base import SecurityError
from tests.utils import temporary_registered_dir

# ============================================================================
# Test 1: Basic Pattern Schema and Validation
# ============================================================================


class TestPatternSchemas:
    """Test schema validation for all Pattern types."""

    def test_address_pattern_valid(self) -> None:
        """Test AddressPattern with valid address using model_validate."""
        pattern = AddressPattern.model_validate({"_addr_": "list"})
        assert pattern.address == "list"
        assert pattern.file is None

    def test_address_pattern_empty_address(self) -> None:
        """Test AddressPattern rejects empty address."""
        with pytest.raises(ValidationError):
            AddressPattern.model_validate({"_addr_": ""})

    def test_address_pattern_with_file(self, tmp_path: Path) -> None:
        """Test AddressPattern with file path."""
        test_file = tmp_path / "test.py"
        test_file.write_text("def foo(): pass")
        assert AddressPattern.model_validate({"_addr_": "foo", "_file_": test_file}).file == test_file

    def test_attribute_pattern_valid(self) -> None:
        """Test AttributePattern with valid attribute."""
        assert AttributePattern.model_validate({"_attr_": "append"}).attribute == "append"

    def test_attribute_pattern_empty_attribute(self) -> None:
        """Test AttributePattern rejects empty attribute."""
        with pytest.raises(ValidationError):
            AttributePattern.model_validate({"_attr_": ""})

    def test_attribute_pattern_invalid_identifier(self) -> None:
        """Test AttributePattern rejects invalid identifier."""
        with pytest.raises(SecurityError):
            AttributePattern.model_validate({"_attr_": "123invalid"})

    def test_attribute_pattern_private_member(self) -> None:
        """Test AttributePattern rejects private members."""
        # Validation during model_validate raises SecurityError wrapped in ValidationError context
        with pytest.raises((ValidationError, SecurityError)):
            AttributePattern.model_validate({"_attr_": "__private"})

    def test_attribute_pattern_protected_member(self) -> None:
        """Test AttributePattern rejects protected members."""
        # Validation during model_validate raises SecurityError wrapped in ValidationError context
        with pytest.raises((ValidationError, SecurityError)):
            AttributePattern.model_validate({"_attr_": "_protected"})

    def test_call_pattern_valid(self) -> None:
        """Test CallPattern with valid call."""
        assert CallPattern.model_validate({"_call_": {"a": 1, "b": 2}}).call == {"a": 1, "b": 2}

    def test_call_pattern_empty_call(self) -> None:
        """Test CallPattern with empty call."""
        assert CallPattern.model_validate("_call_").call == {}

    def test_call_pattern_invalid_string(self) -> None:
        """Test CallPattern rejects invalid string."""
        with pytest.raises(ValidationError, match="Invalid call pattern: invalid"):
            CallPattern.model_validate("invalid")

    def test_bind_pattern_valid(self) -> None:
        """Test BindPattern with valid bind."""
        assert BindPattern.model_validate({"_bind_": {"a": 1}}).bind == {"a": 1}

    def test_bind_pattern_empty_bind(self) -> None:
        """Test BindPattern rejects empty bind."""
        with pytest.raises(ValidationError):
            BindPattern.model_validate({"_bind_": {}})

    def test_object_pattern_valid(self) -> None:
        """Test ObjectPattern with valid object."""
        assert ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}]}).patterns == (
            AddressPattern.model_validate({"_addr_": "list"}),
        )

    def test_object_pattern_tuple_format(self) -> None:
        """Test ObjectPattern with tuple format."""
        assert ObjectPattern.model_validate(["_obj_", {"_addr_": "list"}]).patterns == (
            AddressPattern.model_validate({"_addr_": "list"}),
        )

    def test_object_pattern_empty_object(self) -> None:
        """Test ObjectPattern rejects empty object."""
        with pytest.raises(ValidationError):
            ObjectPattern.model_validate({"_obj_": []})

    def test_pattern_frozen(self) -> None:
        """Test that patterns are frozen (immutable)."""
        with pytest.raises(ValidationError):
            AddressPattern.model_validate({"_addr_": "list"}).address = "dict"  # type: ignore

    def test_pattern_extra_forbid(self) -> None:
        """Test that patterns forbid extra fields."""
        with pytest.raises(ValidationError):
            AddressPattern.model_validate({"_addr_": "list", "extra": "field"})


# ============================================================================
# Test 2: Pattern Build Functions
# ============================================================================


class TestPatternBuild:
    """Test build methods for all Pattern types."""

    def test_address_pattern_build_builtin(self) -> None:
        """Test AddressPattern.build with builtin."""
        result = AddressPattern.model_validate({"_addr_": "list"}).build()
        assert len(result.runs) == 1
        assert result.runs[0] is list
        assert len(result.patterns) == 1

    def test_address_pattern_build_module(self) -> None:
        """Test AddressPattern.build with module import."""
        result = AddressPattern.model_validate({"_addr_": "collections.Counter"}).build()
        assert len(result.runs) == 1
        assert result.runs[0] is Counter

    def test_address_pattern_build_with_file(self, tmp_path: Path) -> None:
        """Test AddressPattern.build with file path."""
        test_file = tmp_path / "mymodule.py"
        test_file.write_text("def my_func(): return 42")
        # Need to allow the custom module temporarily
        with temporary_registered_dir(tmp_path):
            result = AddressPattern.model_validate({"_addr_": "my_func", "_file_": test_file}).build()
            assert len(result.runs) == 1
            assert callable(result.runs[0])
            assert result.runs[0]() == 42

    def test_attribute_pattern_build_success(self) -> None:
        """Test AttributePattern.build with valid attribute."""
        result = AttributePattern.model_validate({"_attr_": "append"}).build(PatternResult(runs=[list]))
        assert len(result.runs) == 1
        assert result.runs[0] is list.append

    def test_attribute_pattern_build_no_object(self) -> None:
        """Test AttributePattern.build fails with no object."""
        res = AttributePattern.model_validate({"_attr_": "append"}).build().runs[0]
        assert callable(res)
        data: list = []
        assert res(data) == data.append

    def test_attribute_pattern_build_missing_attribute(self) -> None:
        """Test AttributePattern.build fails with missing attribute."""
        with pytest.raises(InstantiationError, match="Attribute .* not found"):
            AttributePattern.model_validate({"_attr_": "nonexistent"}).build(PatternResult(runs=[list]))

    def test_call_pattern_build_success(self) -> None:
        """Test CallPattern.build with callable."""

        def add(a: Any, b: Any) -> Any:
            return a + b

        result = CallPattern.model_validate({"_call_": {"a": 1, "b": 2}}).build(PatternResult(runs=[add]))
        assert len(result.runs) == 1
        assert result.runs[0] == 3

    def test_call_pattern_build_no_args(self) -> None:
        """Test CallPattern.build with no arguments."""
        result = CallPattern.model_validate({"_call_": {}}).build(PatternResult(runs=[list]))
        assert len(result.runs) == 1
        assert result.runs[0] == []

        result = CallPattern.model_validate("_call_").build(PatternResult(runs=[list]))
        assert len(result.runs) == 1
        assert result.runs[0] == []

    def test_call_pattern_build_no_object(self) -> None:
        """Test CallPattern.build fails with no object."""
        with pytest.raises(InstantiationError, match="No object to call"):
            CallPattern.model_validate({"_call_": {}}).build()

    def test_call_pattern_build_not_callable(self) -> None:
        """Test CallPattern.build fails with non-callable."""
        with pytest.raises(InstantiationError, match="not callable"):
            CallPattern.model_validate("_call_").build(PatternResult(runs=[42]))

    def test_bind_pattern_build_success(self) -> None:
        """Test BindPattern.build with callable."""

        def add(a: Any, b: Any) -> Any:
            return a + b

        result = BindPattern.model_validate({"_bind_": {"a": 10}}).build(PatternResult(runs=[add]))
        assert len(result.runs) == 1
        assert callable(result.runs[0])
        assert result.runs[0](b=5) == 15

    def test_bind_pattern_build_no_object(self) -> None:
        """Test BindPattern.build fails with no object."""
        with pytest.raises(InstantiationError, match="No object to bind"):
            BindPattern.model_validate({"_bind_": {"a": 1}}).build()

    def test_bind_pattern_build_not_callable(self) -> None:
        """Test BindPattern.build fails with non-callable."""
        with pytest.raises(InstantiationError, match="not callable"):
            BindPattern.model_validate({"_bind_": {"a": 1}}).build(PatternResult(runs=["string"]))

    def test_object_pattern_build_simple(self) -> None:
        """Test ObjectPattern.build with simple pattern."""
        result = ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}]}).build()
        assert len(result.runs) == 1
        assert result.runs[0] is list

        result = ObjectPattern.model_validate(["_obj_", {"_addr_": "list"}]).build()
        assert len(result.runs) == 1
        assert result.runs[0] is list

    def test_object_pattern_build_chain(self) -> None:
        """Test ObjectPattern.build with chained patterns."""
        result = ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}, "_call_"]}).build()
        assert len(result.runs) == 1
        assert result.runs[0] == []

        result = ObjectPattern.model_validate(["_obj_", {"_addr_": "list"}, "_call_"]).build()
        assert len(result.runs) == 1
        assert result.runs[0] == []

    def test_object_pattern_build_nested(self) -> None:
        """Test ObjectPattern.build with nested patterns."""
        result = ObjectPattern.model_validate({"_obj_": [["_obj_", {"_addr_": "dict"}], "_call_"]}).build()
        assert len(result.runs) == 1
        assert result.runs[0] == {}

        result = ObjectPattern.model_validate(["_obj_", ["_obj_", {"_addr_": "dict"}], "_call_"]).build()
        assert len(result.runs) == 1
        assert result.runs[0] == {}

    def test_object_pattern_build_invalid_content(self) -> None:
        """Reject invalid steps before building the chain."""
        with pytest.raises(ValidationError, match="extra_forbidden"):
            ObjectPattern.model_validate({"_obj_": [{"invalid": "pattern"}]})

    def test_pattern_result_immutability(self) -> None:
        """Test that PatternResult preserves previous state."""
        initial = PatternResult(runs=[list])
        pattern = AddressPattern.model_validate({"_addr_": "dict"})
        result = pattern.build(initial)
        # Original should be unchanged
        assert len(initial.runs) == 1
        assert initial.runs[0] is list
        # New result should have both
        assert len(result.runs) == 2
        assert result.runs[0] is list
        assert result.runs[1] is dict

    def test_address_pattern_tuple_format_with_file(self, tmp_path: Path) -> None:
        """Test AddressPattern with tuple format including file path."""
        test_file = tmp_path / "module.py"
        test_file.write_text("value = 42")

        with temporary_registered_dir(tmp_path):
            # Test tuple format ["_addr_", address, file]
            pattern = AddressPattern.model_validate(["_addr_", "module.value", test_file])
            assert pattern.address == "module.value"
            assert pattern.file == test_file
            assert pattern.build().runs[0] == 42

    def test_address_pattern_tuple_format_validation_error(self) -> None:
        """Test AddressPattern tuple format with invalid data."""
        with pytest.raises(ValidationError, match="path_not_file"):
            AddressPattern.model_validate(["_addr_", 123, "not_a_path"])

    def test_address_pattern_early_return(self) -> None:
        """Test AddressPattern validator early return for existing instance."""
        existing = AddressPattern.model_validate({"_addr_": "list"})
        assert AddressPattern.model_validate(existing) is existing

    def test_attribute_pattern_nested_attribute_not_found(self) -> None:
        """Test AttributePattern with nested attribute where intermediate fails."""

        # Create a simple object with an attribute that doesn't have the nested attribute
        class SimpleObj:
            value = 10

        with pytest.raises(InstantiationError) as exc_info:
            AttributePattern.model_validate({"_attr_": "value.nonexistent"}).build(PatternResult(runs=[SimpleObj]))

        # Should mention intermediate object
        error_msg = str(exc_info.value)
        assert "intermediate object" in error_msg
        assert "nonexistent" in error_msg

    def test_call_pattern_early_return(self) -> None:
        """Test CallPattern validator early return for existing instance."""
        existing = CallPattern.model_validate({"_call_": {"a": 1}})
        assert CallPattern.model_validate(existing) is existing

    def test_call_pattern_serializer_empty_call(self) -> None:
        """Test CallPattern serializes empty call to string '_call_'."""
        assert CallPattern.model_validate("_call_").model_dump() == "_call_"

    def test_object_pattern_early_return(self) -> None:
        """Test ObjectPattern validator early return for existing instance."""
        existing = ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}]})
        assert ObjectPattern.model_validate(existing) is existing

    def test_object_pattern_multiple_results_error(self) -> None:
        """Test ObjectPattern fails when build results in multiple objects."""
        # Manually create a scenario where we get multiple runs
        # This shouldn't happen normally, but we test the error handling
        with patch.object(AddressPattern, "build") as mock_build:
            # Make the build return a PatternResult with multiple runs
            mock_build.return_value = PatternResult(
                patterns=[AddressPattern.model_validate({"_addr_": "list"})],
                runs=[list, dict],  # Multiple runs
                depth=0,
                deadline=time.monotonic() + MAX_RECURSION_TIME,
            )
            with pytest.raises(InstantiationError, match="did not result in a single object"):
                ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}]}).build()


# ============================================================================
# Test 3: Instantiate Function Integration
# ============================================================================


class TestInstantiateFunction:
    """Test the main instantiate function."""

    @pytest.mark.parametrize(
        "value",
        [42, 3.14, True, False, None, b"bytes", Path("/tmp/test"), "hello", {"a": 1, "b": 2}, [1, 2, 3], (1, 2, 3)],
        ids=["integer", "float", "true", "false", "none", "bytes", "path", "string", "dict", "list", "tuple"],
    )
    def test_instantiate_value(self, value: Any) -> None:
        """Test instantiate with various primitive values."""
        assert instantiate(value) == value

    def test_instantiate_nested_structures(self) -> None:
        """Test instantiate with nested structures."""
        config = {"a": [1, 2, {"b": 3}], "c": {"d": [4, 5]}}
        result = instantiate(config)
        assert result == config

    def test_instantiate_simple_address(self) -> None:
        """Test instantiate with simple address pattern."""
        assert instantiate(["_obj_", {"_addr_": "list"}]) is list

    def test_instantiate_call_pattern(self) -> None:
        """Test instantiate with call pattern."""
        assert instantiate(["_obj_", {"_addr_": "list"}, {"_call_": {}}]) == []

    def test_instantiate_dict_creation(self) -> None:
        """Test instantiate creating dict with items."""
        assert instantiate(["_obj_", {"_addr_": "dict"}, {"_call_": {"a": 1, "b": 2}}]) == {"a": 1, "b": 2}

    def test_instantiate_bind_pattern(self) -> None:
        """Test instantiate with bind pattern."""
        result = instantiate(["_obj_", {"_addr_": "int"}, {"_bind_": {"base": 16}}])
        assert callable(result)
        assert result("FF") == 255

    def test_instantiate_nested_objects(self) -> None:
        """Test instantiate with nested object patterns."""
        result = instantiate(
            {
                "list_class": ["_obj_", {"_addr_": "list"}],
                "empty_list": ["_obj_", {"_addr_": "list"}, {"_call_": {}}],
                "dict_with_items": ["_obj_", {"_addr_": "dict"}, {"_call_": {"x": 10, "y": 20}}],
            }
        )
        assert result["list_class"] is list
        assert result["empty_list"] == []
        assert result["dict_with_items"] == {"x": 10, "y": 20}

    def test_instantiate_complex_nested_config(self) -> None:
        """Test instantiate with complex nested configuration."""
        config = {
            "name": "test",
            "count": 42,
            "factory": ["_obj_", {"_addr_": "list"}],
            "items": [
                ["_obj_", {"_addr_": "dict"}, {"_call_": {"a": 1}}],
                ["_obj_", {"_addr_": "dict"}, {"_call_": {"b": 2}}],
            ],
        }
        result = instantiate(config)
        assert result["name"] == "test"
        assert result["count"] == 42
        assert result["factory"] is list
        assert result["items"][0] == {"a": 1}
        assert result["items"][1] == {"b": 2}

    def test_instantiate_invalid_pattern(self) -> None:
        """Test instantiate with invalid pattern."""
        assert instantiate(["_pattern_", {"random": "data"}]) == ["_pattern_", {"random": "data"}]

    def test_instantiate_partial_application(self) -> None:
        """Test instantiate creating partial function."""
        result = instantiate(["_obj_", {"_addr_": "pow"}, {"_bind_": {"exp": 2}}])
        assert callable(result)
        assert result(base=5) == 25

    def test_instantiate_with_mapping_subclass(self) -> None:
        """Test instantiate with non-dict Mapping subclass."""
        result = instantiate(OrderedDict([("a", 1), ("b", OrderedDict([("c", 2)]))]))
        assert isinstance(result, OrderedDict)
        assert result["a"] == 1
        assert isinstance(result["b"], OrderedDict)
        assert result["b"]["c"] == 2

    def test_instantiate_unrecognized_type_warning(self) -> None:
        """Test instantiate logs warning for unrecognized types."""

        # Custom class that's not a recognized type
        class CustomType:
            def __init__(self) -> None:
                self.value = 42

        obj = CustomType()
        with patch.object(instantiate.__globals__["logger"], "warning") as mock_warning:
            assert instantiate(obj) is obj
            mock_warning.assert_called_once()
            assert "Unrecognized configuration type" in mock_warning.call_args[0][0]
            assert "CustomType" in mock_warning.call_args[0][0]


# ============================================================================
# Test 4: Security and Injection Attack Tests
# ============================================================================


class TestSecurityAndInjectionAttacks:
    """Test security features and attempt injection attacks."""

    def test_private_member_access(self) -> None:
        """Test that private members cannot be accessed."""
        # This raises SecurityError during validation, which is caught and wrapped
        with pytest.raises((ValidationError, SecurityError)):
            instantiate(["_obj_", {"_addr_": "list"}, {"_attr_": "__class__"}])

    def test_protected_member_access(self) -> None:
        """Test that protected members cannot be accessed."""
        with pytest.raises((ValidationError, SecurityError)):
            instantiate(["_obj_", {"_addr_": "list"}, {"_attr_": "_abc_impl"}])

    def test_safe_builtin_access_allowed(self) -> None:
        """Test that safe builtins are allowed."""
        assert instantiate(["_obj_", {"_addr_": "len"}]) is len

    def test_math_module_allowed(self) -> None:
        """Test that math module is allowed by default."""
        assert instantiate(["_obj_", {"_addr_": "math.sqrt"}]) is math.sqrt

    def test_injection_attempt_via_import(self) -> None:
        """Test that __import__ is blocked."""
        with pytest.raises(SecurityError, match="__import__"):
            instantiate(["_obj_", {"_addr_": "__import__"}])


# ============================================================================
# Test 5: Attribute Access Restrictions and Pattern Edge Cases
# ============================================================================


class TestAttributeAccessAndPatternEdgeCases:
    """Test that attribute access restrictions still apply, plus pattern build edge cases."""

    def test_conclusion_security_is_layered(self) -> None:
        """Demonstrate that security is properly layered."""
        # Private member protection
        with pytest.raises(SecurityError, match="__class__"):
            instantiate(["_obj_", {"_addr_": "list"}, {"_attr_": "__class__"}])

    def test_recursion_time_exceeded_in_validate_pattern_result(self) -> None:
        """Test that validate_pattern_result raises error when time exceeded."""
        pattern = AddressPattern.model_validate({"_addr_": "dict"})
        with pytest.raises(InstantiationError, match="Maximum recursion time exceeded"):
            pattern.build(PatternResult(runs=[list], depth=0, deadline=time.monotonic() - 1))

    def test_call_pattern_validate_list_tuple_format(self) -> None:
        """Test CallPattern tuple/list shorthand conversion."""
        pattern = CallPattern.model_validate(["_call_", 1, 2, 3])
        assert pattern.call == [1, 2, 3]

    def test_address_and_object_validator_return_existing_instance(self) -> None:
        """Test low-level validators return existing instances unchanged."""
        addr = AddressPattern.model_validate({"_addr_": "list"})
        obj = ObjectPattern.model_validate({"_obj_": [{"_addr_": "list"}]})
        validate_addr: Any = AddressPattern._validate_raw
        validate_obj: Any = ObjectPattern._validate_raw
        assert validate_addr(addr) is addr
        assert validate_obj(obj) is obj

    def test_call_pattern_serializer_list_and_scalar(self) -> None:
        """Test CallPattern serializer branches for list and scalar call payloads."""
        list_call = CallPattern.model_validate({"_call_": [1, 2]})
        assert list_call.model_dump() == ["_call_", 1, 2]

        scalar_call = CallPattern.model_validate({"_call_": 10})
        assert scalar_call.model_dump() == {"_call_": 10}

    def test_bind_pattern_validate_and_serialize_list(self) -> None:
        """Test BindPattern tuple/list shorthand conversion and serialization."""
        pattern = BindPattern.model_validate(["_bind_", 1, 2])
        assert pattern.bind == [1, 2]
        assert pattern.model_dump() == ["_bind_", 1, 2]

    def test_bind_pattern_build_with_list_and_scalar_param(self) -> None:
        """Test BindPattern build for list and scalar binding parameter branches."""
        list_bound = BindPattern.model_validate({"_bind_": [5]}).build(PatternResult(runs=[int]))
        assert callable(list_bound.runs[0])
        assert list_bound.runs[0]() == 5

        scalar_bound = BindPattern.model_validate({"_bind_": "7"}).build(PatternResult(runs=[int]))
        assert callable(scalar_bound.runs[0])
        assert scalar_bound.runs[0]() == 7


class TestRecursionDepthProtection:
    """Test protection against deep recursion attacks."""

    def test_deep_nesting_blocked(self) -> None:
        """Test that deeply nested configurations are blocked."""
        # Create a deeply nested configuration
        config: dict[str, Any] = {"_obj_": ["int"]}
        for _ in range(MAX_RECURSION_DEPTH):  # Exceed MAX_RECURSION_DEPTH (100)
            config = {"_obj_": [{"_addr_": "dict"}, {"_call_": {"value": config}}]}
        with pytest.raises(ValidationError, match="Maximum recursion depth exceeded"):
            instantiate(config)

    def test_recursive_dict_structure(self) -> None:
        """Test protection against recursive dictionary structures."""
        # Create nested dicts with object patterns
        config: dict[str, Any] = {"_obj_": [{"_addr_": "dict"}, {"_call_": {"value": "test"}}]}
        for i in range(MAX_RECURSION_DEPTH):
            config = {"_obj_": [{"_addr_": "dict"}, {"_call_": {f"level_{i}": config}}]}
        # This should trigger depth protection
        with pytest.raises(ValidationError, match="Maximum recursion depth exceeded"):
            instantiate(config)

    def test_recursive_list_structure(self) -> None:
        """Test protection against recursive list structures."""
        config: list[Any] = [1, 2, 3]
        for _ in range(MAX_RECURSION_DEPTH):
            config = [config]
        with pytest.raises(InstantiationError, match="Maximum recursion depth.*exceeded"):
            instantiate(config)


class TestAttributeValidationImprovements:
    """Test improved attribute validation."""

    @pytest.mark.parametrize(
        "dunder",
        [
            "__subclasses__",
            "__bases__",
            "__globals__",
            "__code__",
            "__dict__",
            "__class__",
            "__mro__",
            "__init__",
            "__import__",
        ],
    )
    def test_block_dangerous_dunders(self, dunder: str) -> None:
        """Test that dangerous dunder methods are blocked."""
        with pytest.raises(SecurityError, match=dunder):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": dunder}]})

    def test_block_non_ascii_attributes(self) -> None:
        """Test that non-ASCII attribute names are blocked."""
        # Try to use Unicode lookalikes
        with pytest.raises(SecurityError, match="Non-ASCII"):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": "ｒｅａｌ"}]})  # Full-width characters

        with pytest.raises(SecurityError, match="Non-ASCII"):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": "реаl"}]})  # Cyrillic characters

    def test_block_whitespace_in_attributes(self) -> None:
        """Test that attributes with whitespace are blocked."""
        with pytest.raises(SecurityError, match="Invalid attribute"):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": " real"}]})

        with pytest.raises(SecurityError, match="Invalid attribute"):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": "real "}]})

        with pytest.raises(SecurityError, match="Invalid attribute"):
            instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": "re al"}]})

    def test_normal_attributes_allowed(self) -> None:
        """Test that normal attributes still work."""
        result = instantiate({"_obj_": [{"_addr_": "int"}, {"_attr_": "real"}]})
        assert result == int.real


class MockTime:
    """Mock time.monotonic to simulate elapsed time."""

    def __init__(self, times: int, original_time: Callable[[], float]) -> None:
        """Initialize the mock time."""
        self.calls = 0
        self.times = times
        self.original_time = original_time

    def __call__(self) -> float:
        """Return simulated time."""
        self.calls += 1
        if self.calls < self.times:
            return self.original_time()
        else:
            return self.original_time() + MAX_RECURSION_TIME + 1


class TestTimeoutProtection:
    """Test timeout protection for instantiation."""

    def test_instantiate_respects_timeout(self) -> None:
        """Test that instantiate enforces timeout limit."""
        # Create a configuration that will take longer than allowed by mocking time to simulate elapsed time
        with patch.dict(instantiate.__globals__, {"monotonic": MockTime(2, time.monotonic)}):
            with pytest.raises(InstantiationError, match="Maximum recursion time exceeded"):
                instantiate({"a": 1, "b": 2, "c": 3})

    def test_instantiate_timeout_propagates_through_nested_calls(self) -> None:
        """Test that timeout is checked in nested instantiation."""
        with patch.dict(instantiate.__globals__, {"monotonic": MockTime(3, time.monotonic)}):
            with pytest.raises(InstantiationError, match="Maximum recursion time exceeded"):
                instantiate({"outer": {"inner": {"deep": {"value": 42}}}})


class TestErrorMessageSanitization:
    """Test that error messages don't leak sensitive information."""

    def test_attribute_error_doesnt_expose_object_repr(self) -> None:
        """Test that attribute errors don't expose object representation."""
        cfg = {"_obj_": [{"_addr_": "int"}, {"_attr_": "nonexistent"}]}
        with pytest.raises(InstantiationError) as exc_info:
            instantiate(cfg)
        # Should mention type but not repr of object
        assert "type" in str(exc_info.value)
        assert "nonexistent" in str(exc_info.value)
        # Should not contain actual repr like "<class 'int'>"
        assert "<class" not in str(exc_info.value)

    def test_call_error_doesnt_expose_object_repr(self) -> None:
        """Test that call errors don't expose object representation."""
        # int() is callable so this won't fail - use str instead which returns an instance
        cfg = {"_obj_": [{"_addr_": "str"}, {"_call_": {}}, {"_call_": {}}]}
        with pytest.raises(InstantiationError) as exc_info:
            instantiate(cfg)
        # Should mention it's not callable without exposing internals
        assert "not callable" in str(exc_info.value)
        assert "str" in str(exc_info.value)


# ============================================================================
# Test 7: Custom Pattern Registration
# ============================================================================


class TestCustomPatternRegistration:
    """Test registration of custom patterns via register_pattern."""

    def test_register_custom_pattern_and_instantiate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test registering a custom pattern and using it in ObjectPattern."""

        # Define a custom pattern that multiplies a value
        class MultiplyPattern(BasePattern):
            """Pattern that multiplies the last result by a factor."""

            factor: int = Field(alias="_multiply_")
            """The multiplication factor."""

            def build(self, result: Optional[PatternResult] = None) -> PatternResult:
                """Build the pattern by multiplying the last result."""
                res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
                if not runs:
                    raise InstantiationError("No value to multiply.")
                runs, last = runs[:-1], runs[-1]
                if not isinstance(last, (int, float)):
                    raise InstantiationError(f"Cannot multiply non-numeric type: {type(last).__name__}")
                new_value = last * self.factor
                return res_t(patterns=ptns + [self], runs=runs + [new_value], depth=depth, deadline=deadline)

        # Use monkeypatch to set a clean _patterns list for this test
        test_patterns: list[type[BasePattern]] = []
        monkeypatch.setitem(register_pattern.__globals__, "_patterns", test_patterns)
        # Register the custom pattern
        register_pattern(MultiplyPattern)
        # Verify it was registered
        assert any(isinstance(p, type) and issubclass(p, MultiplyPattern) for p in test_patterns)
        # Use the custom pattern in an ObjectPattern
        # Create a value and multiply it
        config = {
            "_obj_": [
                {"_addr_": "int"},  # Get the int class
                {"_call_": ["10"]},  # Call int("10") to get 10
                {"_multiply_": 3},  # Multiply by 3
            ]
        }
        result = instantiate(config)
        assert result == 30, f"Expected 30, got {result}"

    def test_register_custom_pattern_with_nested_objects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test custom pattern works with nested object instantiation."""

        # Define a custom pattern that adds a prefix to strings
        class PrefixPattern(BasePattern):
            """Pattern that adds a prefix to the last string result."""

            prefix: str = Field(alias="_prefix_")
            """The prefix to add."""

            def build(self, result: Optional[PatternResult] = None) -> PatternResult:
                """Build the pattern by adding prefix to the last result."""
                res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
                if not runs:
                    raise InstantiationError("No value to prefix.")
                runs, last = runs[:-1], runs[-1]
                if not isinstance(last, str):
                    raise InstantiationError(f"Cannot prefix non-string type: {type(last).__name__}")
                new_value = self.prefix + last
                return res_t(patterns=ptns + [self], runs=runs + [new_value], depth=depth, deadline=deadline)

        # Use monkeypatch to set a clean _patterns list for this test
        test_patterns: list[type[BasePattern]] = []
        monkeypatch.setitem(register_pattern.__globals__, "_patterns", test_patterns)

        # Register the custom pattern
        register_pattern(PrefixPattern)

        # Use it in nested configuration
        config = {
            "greeting": [
                "_obj_",
                {"_addr_": "str"},
                {"_call_": ["World"]},
                {"_prefix_": "Hello, "},
            ],
            "farewell": [
                "_obj_",
                {"_addr_": "str"},
                {"_call_": ["Goodbye"]},
                {"_prefix_": "See you! "},
            ],
        }

        result = instantiate(config)
        assert result["greeting"] == "Hello, World"
        assert result["farewell"] == "See you! Goodbye"

    def test_custom_pattern_error_handling(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that custom pattern errors are properly raised."""

        class StrictTypePattern(BasePattern):
            """Pattern that only accepts specific types."""

            check_type: str = Field(alias="_checktype_")

            def build(self, result: Optional[PatternResult] = None) -> PatternResult:
                res_t, ptns, runs, depth, deadline = validate_pattern_result(result)
                if not runs:
                    raise InstantiationError("No value to check.")
                runs, last = runs[:-1], runs[-1]
                expected_type = {"list": list, "dict": dict, "str": str}.get(self.check_type)
                if expected_type is None or not isinstance(last, expected_type):
                    raise InstantiationError(
                        f"Type check failed: expected {self.check_type}, got {type(last).__name__}"
                    )
                return res_t(patterns=ptns + [self], runs=runs + [last], depth=depth, deadline=deadline)

        # Use monkeypatch to set a clean _patterns list for this test
        test_patterns: list[type[BasePattern]] = []
        monkeypatch.setitem(register_pattern.__globals__, "_patterns", test_patterns)
        register_pattern(StrictTypePattern)
        # This should fail type check
        config = ["_obj_", {"_addr_": "list"}, {"_call_": []}, {"_checktype_": "dict"}]
        with pytest.raises(InstantiationError, match="Type check failed: expected dict, got list"):
            instantiate(config)


@pytest.mark.parametrize("deferred", [False, True])
def test_attribute_reads_each_segment_once(deferred: bool) -> None:
    """Read each property once even when the final value is None."""
    reads: list[str] = []

    class Source:
        @property
        def child(self) -> "Source":
            reads.append("child")
            return self

        @property
        def value(self) -> None:
            reads.append("value")

    pattern = AttributePattern.model_validate({"_attr_": "child.value"})
    if deferred:
        assert pattern.build().runs[0](Source()) is None
    else:
        assert pattern.build(PatternResult(runs=[Source()])).runs == [None]
    assert reads == ["child", "value"]


def test_self_reference_still_reports_intermediate_attribute_failure() -> None:
    """Report the failing segment by position when real returns its owner."""
    pattern = AttributePattern.model_validate({"_attr_": "real.missing"})
    with pytest.raises(InstantiationError, match="missing.*intermediate object.*real.missing"):
        pattern.build(PatternResult(runs=[1]))


@pytest.mark.parametrize("alias", ["_call_", "_bind_"])
def test_argument_snapshot_preserves_local_sharing_and_opaque_values(alias: str) -> None:
    """Snapshot containers without duplicating shared values or opaque objects."""
    token = object()
    shared = [token]
    raw = {alias: {"left": (shared,), "right": shared}}
    if alias == "_call_":
        args = CallPattern.model_validate(raw).call
    else:
        args = BindPattern.model_validate(raw).bind
    shared.clear()
    assert isinstance(args["left"], tuple)
    assert args["left"][0] is args["right"]
    assert args["right"][0] is token


@pytest.mark.parametrize(("model", "alias"), [(CallPattern, "_call_"), (BindPattern, "_bind_")])
def test_argument_cycle_fails_during_validation(model: type[BasePattern], alias: str) -> None:
    """Reject cycles before argument traversal can recurse indefinitely."""
    cycle: list[Any] = []
    cycle.append({"back": cycle})
    with pytest.raises(ValidationError):
        model.model_validate({alias: cycle})


def test_extra_key_rejects_chain_before_nested_execution() -> None:
    """Reject extra fields before evaluating their nested chains."""
    config = {"_obj_": [{"_addr_": "list"}], "extra": ["_obj_", {"_addr_": "int"}, {"_call_": ["bad"]}]}
    with pytest.raises(ValidationError) as error:
        instantiate({"nested": config})
    assert any(item["type"] == "extra_forbidden" and item["loc"] == ("extra",) for item in error.value.errors())


def test_registered_coercion_precedes_exact_match_for_new_chains(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply registration order without reinterpreting validated chains."""

    class NumericPattern(BasePattern):
        number: int = Field(alias="_addr_")

        def build(self, result: Optional[PatternResult] = None) -> PatternResult:
            return PatternResult(runs=[self.number])

    monkeypatch.setitem(register_pattern.__globals__, "_patterns", [])
    raw = ["_obj_", {"_addr_": "42"}]
    original = ObjectPattern.model_validate(raw)
    register_pattern(NumericPattern)
    assert instantiate(raw) == 42
    assert isinstance(original.patterns[0], AddressPattern)


def test_final_callback_may_finish_at_deadline_but_not_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """Include the last callback in the traversal time budget."""
    now = 0.0

    def finish(delay: float) -> float:
        nonlocal now
        now += delay
        return delay

    monkeypatch.setattr(math, "sqrt", finish)
    with patch.dict(instantiate.__globals__, {"monotonic": lambda: now}):
        chain = ["_obj_", {"_addr_": "math.sqrt"}]
        assert instantiate([*chain, {"_call_": [MAX_RECURSION_TIME]}]) == MAX_RECURSION_TIME
        with pytest.raises(InstantiationError, match="recursion time"):
            instantiate([*chain, {"_call_": [MAX_RECURSION_TIME + 1]}])


def test_callback_validation_error_does_not_replay_nested_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    """Propagate callback validation failures without repeating side effects."""
    calls: list[int] = []

    def record(value: int) -> int:
        calls.append(value)
        return value

    monkeypatch.setattr(math, "sqrt", record)
    nested = ["_obj_", {"_addr_": "math.sqrt"}, {"_call_": [9]}]
    with pytest.raises(ValidationError):
        instantiate(["_obj_", {"_addr_": "structcast.core.instantiator.AddressPattern"}, {"_call_": {"bad": nested}}])
    assert calls == [9]


def test_none_binding_is_a_validation_error() -> None:
    """Reject missing binding arguments before building a partial."""
    with pytest.raises(ValidationError):
        BindPattern.model_validate({"_bind_": None})


def test_recursive_chain_fails_before_execution() -> None:
    """A cycle through object steps must fail validation without exhausting the stack."""
    chain: list[Any] = ["_obj_"]
    chain.append(chain)
    with pytest.raises(ValidationError, match="depth"):
        instantiate(chain)


def test_nested_steps_do_not_start_after_caller_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Share the caller's deadline with every nested chain and argument traversal."""
    now = 0.0
    calls: list[float] = []

    def finish(delay: float) -> float:
        nonlocal now
        now += delay
        calls.append(delay)
        return delay

    monkeypatch.setattr(math, "sqrt", finish)
    late = ["_obj_", {"_addr_": "math.sqrt"}, {"_call_": [2.0]}]
    after = ["_obj_", {"_addr_": "math.sqrt"}, {"_call_": [0.0]}]
    with patch.dict(instantiate.__globals__, {"monotonic": lambda: now}):
        with pytest.raises(InstantiationError, match="recursion time"):
            instantiate(["_obj_", {"_addr_": "list"}, {"_call_": [[late, after]]}], __deadline__=1.0)
    assert calls == [2.0]


def test_obj_marker_after_first_item_is_data() -> None:
    """Only a leading _obj_ declares a chain, so later markers stay ordinary data."""
    assert instantiate(["x", "_obj_"]) == ["x", "_obj_"]


def test_shared_argument_alias_cannot_bypass_depth_limit() -> None:
    """Count an already copied argument's height when it reappears deeper."""
    leaf: list[Any] = []
    for _ in range(MAX_RECURSION_DEPTH // 2 + 10):
        leaf = [leaf]
    deep = leaf
    for _ in range(MAX_RECURSION_DEPTH // 2):
        deep = [deep]
    with pytest.raises(ValidationError, match="Maximum recursion depth exceeded"):
        CallPattern.model_validate({"_call_": {"a": leaf, "b": deep}})
