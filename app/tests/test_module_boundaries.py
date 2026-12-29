"""Guard executable imports (including local imports) and literal SQL in business modules."""

from __future__ import annotations

import ast
import re
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import pytest

from backend.db import Database
from backend.modules.manifest import registered_manifests


APP = Path(__file__).resolve().parents[1]
MODULES = APP / "backend" / "modules"
PREFIX = "backend.modules."
# Most directories map to the manifest key directly. These files are additional
# entry points of an existing feature, not independent navigation modules.
ENTRY_POINTS = {
    "activation": "core", "manifest": "core", "support_diagnostics": "about-diagnostics",
    "acquisition_import": "acquisition", "method_printing": "methods", "spectral_lines": "methods",
    "sample_numbers": "sample-queues", "sample_workbook": "sample-queues",
    "legacy_sources": "legacy-migration", "offline_help": "maintenance", "spectrum_pdf": "spectrum-viewer",
    "spectra": "spectrum-viewer",
}
SHARED = {
    "calculation-profile", "exposure", "import-ledger", "integrations", "result-matrix",
    "spectrum-calibration", "spectrum-observation", "wavelength",
}


def owner(name: str) -> str:
    root = name.split(".")[0]
    return ENTRY_POINTS.get(root, root.replace("_", "-"))


def imports(tree: ast.Module, package: str):
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
            # Forward type references do not load services. Keep the runtime else branch.
            pending.extend(node.orelse)
            continue
        pending.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            if not node.module or base == PREFIX.rstrip("."):
                for alias in node.names:
                    yield f"{base}.{alias.name}"
            else:
                yield base


@pytest.fixture(scope="module")
def sources():
    return {
        path: ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for path in MODULES.rglob("*.py") if path != MODULES / "__init__.py"
    }


def test_source_dependencies_match_public_manifests(sources):
    manifests = {item.key: set(item.dependencies) for item in registered_manifests()}
    graph = {}
    for path, tree in sources.items():
        name = ".".join(path.relative_to(MODULES).with_suffix("").parts).removesuffix(".__init__")
        source = owner(name)
        assert source in manifests or source in SHARED, f"Declare the owner of {name}"
        package = ".".join(path.parent.relative_to(APP).parts)
        graph[name] = set()
        for imported in imports(tree, package):
            if not imported.startswith(PREFIX):
                continue
            module = imported.removeprefix(PREFIX)
            target = owner(module)
            graph[name].add(module)
            if source == target:
                continue
            assert "." not in module, f"{name} imports {module} directly. Use the public module entry."
            if target not in SHARED:
                assert target in manifests.get(source, ()), f"{name} -> {module} is undeclared"
    # Check physical files too, even cycles entirely inside one manifest.
    TopologicalSorter(graph).prepare()


def test_http_and_backend_orchestration_import_only_public_module_entry_points():
    for path in [*(APP / "backend").glob("*.py"), *(APP / "backend/api").glob("*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        package = ".".join(path.parent.relative_to(APP).parts)
        for imported in imports(tree, package):
            if imported.startswith(PREFIX):
                assert "." not in imported.removeprefix(PREFIX), f"{path.name} -> {imported}"


TABLE_GROUPS = {
    "acquisition": ("acquisition_", "hardware_"), "analysis": ("analysis_",),
    "devices": ("device_", "mercury_"), "dispersion": ("dispersion_", "method_calibration_bindings"),
    "legacy-migration": ("legacy_",), "maintenance": ("maintenance_", "help_topics"),
    "methods": ("method_", "methods", "ccd_layouts", "dispersion_calibrations"),
    "postprocessing": ("postprocessing_",), "reports": ("report_", "reports"),
    "result-migration": ("result_",), "sample-queues": ("sample_queue",),
    # v38 moved live capture labels to acquisition. Overrides of imported
    # bands belong to SpectrumSources despite the original v36 table name.
    "spectrum-migration": ("spectrum_migration_", "spectrum_bands", "spectrum_viewer_sample_numbers"),
    "spectrum-viewer": ("spectrum_viewer_",), "auth": ("roles", "role_", "permissions", "user"),
}
SHARED_TABLES = {"app_metadata", "app_settings", "audit_events", "runtime_events", "schema_migrations", "sqlite_sequence"}
SQL_TABLE = re.compile(
    r'\b(?:FROM|JOIN|INTO|UPDATE(?:\s+OR\s+\w+)?)\s+(?:main\.)?["\x60\[]?([a-z_]\w*)\b', re.IGNORECASE,
)


def table_owner(name):
    if name == "legacy_import_entities":
        return "import-ledger"
    # More specific prefixes win, e.g. dispersion_calibrations is the published
    # optical catalog, whereas dispersion_calibration_versions belongs to fitting.
    matches = [(len(prefix), key) for key, prefixes in TABLE_GROUPS.items()
               for prefix in prefixes if name.startswith(prefix)]
    assert matches, f"No schema owner declared for {name}"
    return max(matches)[1]


def test_sql_uses_the_owning_modules_tables(sources, tmp_path):
    database = Database(tmp_path / "schema.sqlite3")
    database.initialize()
    with database.read() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    owners = {name: table_owner(name) for name in tables - SHARED_TABLES}
    violations = []
    for path, tree in sources.items():
        source = owner(path.relative_to(MODULES).parts[0])
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for match in SQL_TABLE.finditer(node.value):
                    table = match[1].lower()
                    if table in owners and owners[table] != source:
                        violations.append(f"{path.name}:{node.lineno} uses {table} owned by {owners[table]}")
    assert not violations, "\n".join(violations)


def test_boundary_checks_cover_local_imports_and_quoted_sql():
    assert table_owner("spectrum_viewer_sample_numbers") == "spectrum-migration"
    assert table_owner("acquisition_sample_numbers") == "acquisition"
    tree = ast.parse("def run():\n    from ..analysis.repository import AnalysisRepository")
    assert list(imports(tree, "backend.modules.reports")) == ["backend.modules.analysis.repository"]
    tree = ast.parse("def save():\n    from .modules.acquisition.work_files import write_sample")
    assert list(imports(tree, "backend")) == ["backend.modules.acquisition.work_files"]
    assert SQL_TABLE.findall('SELECT * FROM "methods" m JOIN [analysis_runs] a ON a.id=m.id') == [
        "methods", "analysis_runs",
    ]
    assert SQL_TABLE.findall("UPDATE OR IGNORE main.acquisition_samples SET finalized=1") == ["acquisition_samples"]
