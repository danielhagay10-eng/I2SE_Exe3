"""Convenient one-command test runner for the Smart Elevator test suite.

Examples:
    python run_tests.py                      # Run ALL tests across tests/
    python run_tests.py call                 # Run only tests/test_call.py
    python run_tests.py elevator building    # Run multiple specific modules
    python run_tests.py -k capacity          # Run only tests matching keyword "capacity"
    python run_tests.py --list               # List all available test modules
    python run_tests.py --list call          # List all test cases inside test_call.py
    python run_tests.py --menu               # Interactive numbered menu
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent / "tests"


def discover_module_names() -> list[str]:
    """Return sorted short names of all `test_*.py` modules inside `tests/`.

    For example, `tests/test_elevator.py` yields `"elevator"`.
    """
    if not TESTS_DIR.exists():
        return []
    return sorted(
        path.stem.removeprefix("test_")
        for path in TESTS_DIR.glob("test_*.py")
        if path.is_file()
    )


def _iter_test_cases(suite: unittest.TestSuite):
    """Recursively yield every individual `unittest.TestCase` inside `suite`."""
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_test_cases(item)
        else:
            yield item


def _filter_suite_by_keyword(
    suite: unittest.TestSuite, keyword: str
) -> unittest.TestSuite:
    """Return a new TestSuite containing only tests whose ID matches `keyword` (case-insensitive)."""
    needle = keyword.lower()
    filtered = unittest.TestSuite()
    for test in _iter_test_cases(suite):
        if needle in test.id().lower():
            filtered.addTest(test)
    return filtered


def _load_target_suite(
    loader: unittest.TestLoader, targets: list[str], available: list[str]
) -> unittest.TestSuite:
    """Build a TestSuite from user-supplied module shortcuts or full unittest paths.

    Args:
        loader: `unittest.TestLoader` instance.
        targets: List of target names (e.g., `["call"]`, `["test_call"]`, or dotted test IDs).
            If empty, discovers all `test_*.py` files under `tests/`.
        available: Short names of discovered test modules (e.g., `["allocator", "building", ...]`).

    Returns:
        Combined `unittest.TestSuite`.

    Raises:
        ValueError: If any requested target cannot be resolved.
    """
    if not targets:
        return loader.discover(start_dir=str(TESTS_DIR), pattern="test_*.py")

    # Ensure `tests/` is importable for direct module/test-case loading
    tests_str = str(TESTS_DIR)
    if tests_str not in sys.path:
        sys.path.insert(0, tests_str)

    combined = unittest.TestSuite()
    for raw_target in targets:
        target = raw_target.strip()
        if not target:
            continue

        # 1. Match short module name (e.g., "call" -> "test_call")
        short = target.removeprefix("test_").removesuffix(".py")
        if short in available and "." not in target:
            combined.addTests(loader.loadTestsFromName(f"test_{short}"))
            continue

        # 2. Otherwise try loading as a full dotted unittest path (e.g., test_call.TestCall.test_direction_up)
        try:
            combined.addTests(loader.loadTestsFromName(target))
        except (ImportError, AttributeError, ValueError) as exc:
            raise ValueError(
                f"Unknown test target {raw_target!r}. "
                f"Available modules: {', '.join(available) or '(none)'}"
            ) from exc

    return combined


def _print_list(
    loader: unittest.TestLoader, targets: list[str], available: list[str]
) -> int:
    """Print available test modules, or individual test cases if specific targets are given."""
    if not available:
        print("No test modules found in tests/.")
        return 1

    if not targets:
        print("Available test modules (run with: python run_tests.py <module>):")
        total = 0
        for name in available:
            suite = _load_target_suite(loader, [name], available)
            count = suite.countTestCases()
            total += count
            print(f"  - {name:<20} ({count} tests)   [tests/test_{name}.py]")
        print(f"\nTotal: {total} tests across {len(available)} modules.")
        return 0

    suite = _load_target_suite(loader, targets, available)
    tests = list(_iter_test_cases(suite))
    print(f"Tests in {', '.join(targets)} ({len(tests)} total):")
    for test in tests:
        doc = (test.shortDescription() or "").strip()
        suffix = f" — {doc}" if doc else ""
        print(f"  - {test.id()}{suffix}")
    return 0


def _interactive_menu(available: list[str]) -> list[str] | None:
    """Display a numbered menu allowing the user to pick all tests or a single module."""
    print("\n=== Smart Elevator Test Runner ===")
    print("  0. Run ALL tests")
    for idx, name in enumerate(available, start=1):
        print(f"  {idx}. {name} (tests/test_{name}.py)")
    print("  q. Quit")

    choice = input("\nChoose option number: ").strip().lower()
    if choice == "q":
        return None
    if choice == "0":
        return []
    if choice.isdigit():
        num = int(choice)
        if 1 <= num <= len(available):
            return [available[num - 1]]

    print(f"Invalid selection: {choice!r}")
    return None


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and run or list the requested Smart Elevator tests."""
    parser = argparse.ArgumentParser(
        description="Run all Smart Elevator tests or a specific module / test case."
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="Optional module names (e.g., call, elevator) or full dotted test IDs. Omit to run all.",
    )
    parser.add_argument(
        "-k",
        "--keyword",
        default=None,
        help="Filter tests by case-insensitive substring match on test ID.",
    )
    parser.add_argument(
        "-l",
        "--list",
        action="store_true",
        help="List available test modules (or test cases inside given targets) without running.",
    )
    parser.add_argument(
        "-m",
        "--menu",
        action="store_true",
        help="Open an interactive numbered menu to choose which tests to run.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Compact output (verbosity=1 instead of 2).",
    )
    args = parser.parse_args(argv)

    available = discover_module_names()
    loader = unittest.TestLoader()

    targets = list(args.targets)
    if args.menu:
        selected = _interactive_menu(available)
        if selected is None:
            return 0
        targets = selected

    try:
        if args.list:
            return _print_list(loader, targets, available)
        suite = _load_target_suite(loader, targets, available)
    except ValueError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 2

    if args.keyword:
        suite = _filter_suite_by_keyword(suite, args.keyword)

    if suite.countTestCases() == 0:
        print("No matching tests found.")
        return 1

    runner = unittest.TextTestRunner(verbosity=1 if args.quiet else 2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
