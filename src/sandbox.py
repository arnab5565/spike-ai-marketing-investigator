"""Isolated Python execution sandbox scoped to a single client's data."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ALLOWED_MODULES = {
    "math",
    "statistics",
    "collections",
    "datetime",
    "itertools",
    "functools",
    "decimal",
    "json",
    "re",
}

FORBIDDEN_CALLS = {
    "open",
    "eval",
    "exec",
    "compile",
    "__import__",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "dir",
}


class SandboxSecurityError(ValueError):
    """Raised when generated analysis code violates sandbox security rules."""


def validate_code_ast(code: str) -> None:
    """Validate generated Python code via AST before execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxSecurityError(f"SyntaxError in analysis code: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_MODULES:
                    raise SandboxSecurityError(
                        f"Import of '{alias.name}' is not permitted in the sandbox."
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_MODULES:
                raise SandboxSecurityError(
                    f"Import from '{node.module}' is not permitted in the sandbox."
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                raise SandboxSecurityError(
                    f"Call to '{node.func.id}()' is not permitted in the sandbox."
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                raise SandboxSecurityError(
                    f"Access to dunder attribute '{node.attr}' is not permitted."
                )


RUNNER_TEMPLATE = '''
import builtins
import json
import math
import statistics
import collections
import datetime
import itertools
import functools
import decimal
import re

with open("client_data.json", "r", encoding="utf-8") as _f:
    _DATA = json.load(_f)

META = _DATA["meta"]
ADS_CAMPAIGN_DAILY = _DATA["ads_campaign_daily"]
ADS_KEYWORD_DAILY = _DATA["ads_keyword_daily"]
ADS_CHANGE_HISTORY = _DATA["ads_change_history"]
GA4_SOURCE_MEDIUM = _DATA["ga4_source_medium"]
GA4_LANDING_PAGE = _DATA["ga4_landing_page"]

_SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
    "enumerate": enumerate, "filter": filter, "float": float, "int": int,
    "len": len, "list": list, "map": map, "max": max, "min": min,
    "pow": pow, "print": print, "range": range, "round": round,
    "set": set, "sorted": sorted, "str": str, "sum": sum, "tuple": tuple,
    "zip": zip, "Exception": Exception, "ValueError": ValueError,
    "KeyError": KeyError, "ZeroDivisionError": ZeroDivisionError,
    "__import__": builtins.__import__,
}

_GLOBALS = {
    "__builtins__": _SAFE_BUILTINS,
    "META": META,
    "ADS_CAMPAIGN_DAILY": ADS_CAMPAIGN_DAILY,
    "ADS_KEYWORD_DAILY": ADS_KEYWORD_DAILY,
    "ADS_CHANGE_HISTORY": ADS_CHANGE_HISTORY,
    "GA4_SOURCE_MEDIUM": GA4_SOURCE_MEDIUM,
    "GA4_LANDING_PAGE": GA4_LANDING_PAGE,
    "math": math,
    "statistics": statistics,
    "collections": collections,
    "datetime": datetime,
    "itertools": itertools,
    "functools": functools,
    "decimal": decimal,
    "json": json,
    "re": re,
}

with open("user_code.py", "r", encoding="utf-8") as _uf:
    _CODE = _uf.read()

exec(compile(_CODE, "<sandbox>", "exec"), _GLOBALS)
'''


def run_sandboxed_python(
    code: str,
    client_data: dict[str, Any],
    timeout_seconds: int = 10,
) -> dict[str, Any]:
    """Execute analysis code in an isolated subprocess with only the authorized client's data."""
    validate_code_ast(code)

    with tempfile.TemporaryDirectory(prefix="spike_sandbox_") as tmpdir:
        tmp_path = Path(tmpdir)
        (tmp_path / "client_data.json").write_text(
            json.dumps(client_data), encoding="utf-8"
        )
        (tmp_path / "user_code.py").write_text(code, encoding="utf-8")
        (tmp_path / "runner.py").write_text(RUNNER_TEMPLATE, encoding="utf-8")

        # Strip environment variables so FIXTURES_DIR, LLM_API_KEY, etc. are invisible.
        clean_env = {
            "PYTHONIOENCODING": "utf-8",
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        }

        try:
            proc = subprocess.run(
                [sys.executable, "-I", "runner.py"],
                cwd=str(tmp_path),
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": f"Execution timed out after {timeout_seconds}s.",
                "stdout": "",
                "code": code,
            }

        if proc.returncode != 0:
            return {
                "ok": False,
                "error": proc.stderr.strip() or f"Exited with code {proc.returncode}",
                "stdout": proc.stdout.strip(),
                "code": code,
            }

        return {
            "ok": True,
            "stdout": proc.stdout.strip(),
            "code": code,
        }
