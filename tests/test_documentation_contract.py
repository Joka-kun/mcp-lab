from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


class ActiveDocumentationContractTests(unittest.TestCase):
    def read(self, name):
        return (DOCS / name).read_text(encoding="utf-8")

    def assert_no_retired_workflow(self, document, phrases):
        for phrase in phrases:
            with self.subTest(document=document, phrase=phrase):
                self.assertNotIn(phrase.casefold(), self.read(document).casefold())

    def test_development_guide_matches_the_current_repository(self):
        content = self.read("development.md")
        for path in (
            "tests/test_control_cli.py",
            "tests/test_core_server.py",
            "tests/test_dependency_lock.py",
            "tests/test_developer_ecosystem_manifest.py",
            "tests/test_docker_contract.py",
            "tests/test_fetch_pinned_artifact.py",
            "tests/test_runtime_verifier.py",
            "tests/test_validate_manifests.py",
        ):
            with self.subTest(path=path):
                self.assertIn(path, content)
        self.assertIn("ROADMAP.md", content)
        self.assert_no_retired_workflow("development.md", (
            "After runtime import",
            "test_migration.py",
            "test_candidate.py",
            "docs/roadmap.md",
            "runtime migration script",
            "two-phase runtime migration",
        ))

    def test_local_agent_guide_describes_the_current_core(self):
        content = self.read("local-agents.md")
        self.assertIn("health", content)
        self.assertIn("capabilities", content)
        self.assertIn("./bin/mcp-lab agent config", content)
        self.assertIn("./bin/mcp-lab server run", content)
        self.assert_no_retired_workflow("local-agents.md", (
            "not yet been imported",
            "two-phase runtime migration",
            "41/42-tool",
            "runtime import and protocol acceptance",
        ))

    def test_recovery_guide_is_about_the_standalone_product(self):
        content = self.read("recovery-and-rollback.md")
        self.assertIn(".state/", content)
        self.assertIn(".secrets/", content)
        self.assertIn("Compose", content)
        self.assertIn("Tunnel ID", content)
        self.assert_no_retired_workflow("recovery-and-rollback.md", (
            "migrator",
            "stager",
            "candidate-*",
            "runtime migration",
            "SOURCE-MANIFEST.json",
        ))

    def test_secrets_guide_matches_the_three_current_services(self):
        content = self.read("secrets.md")
        for service in ("CLI", "tunnel", "agent"):
            with self.subTest(service=service):
                self.assertIn(service, content)
        self.assertIn("never receives the OpenAI Runtime API Key", content)
        self.assert_no_retired_workflow("secrets.md", ("migrator", "stager"))

    def test_tunnel_guide_has_no_legacy_import_gate(self):
        content = self.read("tunnel-setup.md")
        for command in (
            "./bin/mcp-lab setup --tunnel-id",
            "./bin/mcp-lab tunnel doctor",
            "./bin/mcp-lab tunnel start",
            "./bin/mcp-lab tunnel status",
        ):
            with self.subTest(command=command):
                self.assertIn(command, content)
        self.assert_no_retired_workflow("tunnel-setup.md", (
            "not yet been imported",
            "two-phase runtime migration",
            "41/42-tool",
            "do not run setup",
        ))


if __name__ == "__main__":
    unittest.main()
