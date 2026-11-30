import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from pandas.compat._optional import import_optional_dependency

from launcher.runtime_guard import StaleNamespacePackageBlocker, install_stale_namespace_guard


class RuntimeGuardTests(unittest.TestCase):
    def setUp(self):
        self.original_meta_path = list(sys.meta_path)
        self.original_sys_path = list(sys.path)
        self.saved_pytz = sys.modules.pop("pytz", None)
        self.saved_pytz_submodules = {
            key: sys.modules.pop(key)
            for key in list(sys.modules)
            if key.startswith("pytz.")
        }

    def tearDown(self):
        sys.meta_path[:] = self.original_meta_path
        sys.path[:] = self.original_sys_path
        for key in list(sys.modules):
            if key == "pytz" or key.startswith("pytz."):
                sys.modules.pop(key, None)
        if self.saved_pytz is not None:
            sys.modules["pytz"] = self.saved_pytz
        sys.modules.update(self.saved_pytz_submodules)

    def test_stale_namespace_directory_crashes_without_guard_and_recovers_with_guard(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "pytz" / "zoneinfo").mkdir(parents=True)
            sys.path.insert(0, str(root))

            with self.assertRaisesRegex(ImportError, "Can't determine version for pytz"):
                import_optional_dependency("pytz", errors="ignore")

            sys.modules.pop("pytz", None)
            blocker = install_stale_namespace_guard(search_roots=(root,))
            self.assertIsInstance(blocker, StaleNamespacePackageBlocker)
            # Idempotent re-installation returns the existing blocker.
            self.assertIs(install_stale_namespace_guard(search_roots=(root,)), blocker)

            with self.assertRaises(ModuleNotFoundError):
                importlib.import_module("pytz")
            self.assertIsNone(import_optional_dependency("pytz", errors="ignore"))

    def test_real_pytz_package_is_not_blocked_by_guard(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pkg = root / "pytz"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text('__version__ = "2024.1"\n', encoding="utf-8")
            sys.path.insert(0, str(root))

            install_stale_namespace_guard(search_roots=(root,))
            module = import_optional_dependency("pytz", errors="ignore")
            self.assertIsNotNone(module)
            self.assertEqual(module.__version__, "2024.1")

    def test_namespace_directory_outside_search_roots_is_not_blocked(self):
        with TemporaryDirectory() as root_a, TemporaryDirectory() as root_b:
            guarded_root = Path(root_a)
            outside_root = Path(root_b)
            (outside_root / "pytz" / "zoneinfo").mkdir(parents=True)
            sys.path.insert(0, str(outside_root))

            install_stale_namespace_guard(search_roots=(guarded_root,))
            module = importlib.import_module("pytz")
            self.assertIsNone(getattr(module, "__version__", None))


if __name__ == "__main__":
    unittest.main()
