"""Ensure every local manager import ships in the runtime image."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "horus_dashboard_manager"

class RuntimePackagingTests(unittest.TestCase):
    def test_local_imports_are_packaged(self):
        docker = (ROOT / "Dockerfile").read_text().splitlines()
        copies = {parts[1] for line in docker if (parts := line.split()) and parts[0] == "COPY" and len(parts) == 3 and parts[2] == "/" + parts[1]}
        for node in ast.walk(ast.parse((ROOT / "manager.py").read_text())):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            for module in names:
                filename = module.split(".")[0] + ".py"
                if (ROOT / filename).is_file():
                    self.assertIn(filename, copies, f"Missing runtime module: {filename}")

    def test_image_build_imports_real_entrypoint(self):
        docker = (ROOT / "Dockerfile").read_text()
        self.assertIn("import manager;", docker)
        self.assertIn("manager.nanit_latency_upgrade.stage", docker)
