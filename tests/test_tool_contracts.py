import sys
import unittest
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))

from mcp_lab_contracts import (
    DuplicateToolError,
    RegistryFrozenError,
    ToolContract,
    ToolNotFoundError,
    ToolRegistry,
)


def make_contract(name="health", permission="host:health:read"):
    return ToolContract(
        name=name,
        description="Read-only platform health",
        permission=permission,
        input_schema={
            "type": "object",
            "properties": {"verbose": {"type": "boolean"}},
            "required": [],
            "additionalProperties": False,
        },
    )


class ToolContractTests(unittest.TestCase):
    def test_valid_contract_is_created(self):
        contract = make_contract()
        self.assertEqual(contract.name, "health")
        self.assertEqual(contract.timeout_seconds, 30)
        self.assertEqual(contract.to_dict()["input_schema"]["type"], "object")

    def test_input_schema_is_deeply_immutable(self):
        contract = make_contract()
        self.assertIsInstance(contract.input_schema, MappingProxyType)
        with self.assertRaises(TypeError):
            contract.input_schema["additionalProperties"] = True
        with self.assertRaises(TypeError):
            contract.input_schema["properties"]["verbose"]["type"] = "string"

    def test_to_dict_returns_a_detached_copy(self):
        contract = make_contract()
        exported = contract.to_dict()
        exported["input_schema"]["properties"]["verbose"]["type"] = "string"
        self.assertEqual(contract.input_schema["properties"]["verbose"]["type"], "boolean")

    def test_non_json_schema_values_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "JSON serializable"):
            ToolContract(
                name="health",
                description="Read-only health",
                permission="host:health:read",
                input_schema={"type": "object", "properties": {"bad": {"type": "string", "default": object()}}, "additionalProperties": False},
            )

    def test_additional_properties_must_be_disabled(self):
        with self.assertRaisesRegex(ValueError, "additionalProperties=false"):
            ToolContract(
                name="health",
                description="Read-only health",
                permission="host:health:read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": True},
            )

    def test_required_properties_must_exist(self):
        with self.assertRaisesRegex(ValueError, "declared properties"):
            ToolContract(
                name="health",
                description="Read-only health",
                permission="host:health:read",
                input_schema={"type": "object", "properties": {}, "required": ["missing"], "additionalProperties": False},
            )

    def test_permission_must_be_explicit(self):
        with self.assertRaisesRegex(ValueError, "colon-separated"):
            make_contract(permission="*")

    def test_timeout_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 300"):
            ToolContract(
                name="health",
                description="Read-only health",
                permission="host:health:read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                timeout_seconds=301,
            )


class ToolRegistryTests(unittest.TestCase):
    def test_duplicate_tool_names_are_rejected(self):
        registry = ToolRegistry()
        registry.register(make_contract())
        with self.assertRaises(DuplicateToolError):
            registry.register(make_contract())

    def test_list_is_stable_and_sorted(self):
        registry = ToolRegistry()
        registry.register(make_contract("zeta"))
        registry.register(make_contract("alpha"))
        self.assertEqual([item.name for item in registry.list()], ["alpha", "zeta"])

    def test_missing_tool_is_explicit(self):
        with self.assertRaises(ToolNotFoundError):
            ToolRegistry().get("missing")

    def test_frozen_registry_rejects_mutation(self):
        registry = ToolRegistry()
        registry.register(make_contract())
        registry.freeze()
        with self.assertRaises(RegistryFrozenError):
            registry.register(make_contract("other"))


if __name__ == "__main__":
    unittest.main()
