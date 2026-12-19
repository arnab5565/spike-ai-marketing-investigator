"""Deterministic verification of agent figures, IDs, and cause labels against tool outputs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

ID_PATTERN = re.compile(
    r"\b[a-zA-Z0-9_-]+-(?:adscamp|adskw|chg|ga4sm|ga4lp)-[a-zA-Z0-9_-]+\b"
)
DATE_PATTERN = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
TIME_PATTERN = re.compile(r"\b\d{2}:\d{2}(?::\d{2})?\b")
NUM_PATTERN = re.compile(r"(?<![A-Za-z0-9_.-])[-+]?\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?%?")


@dataclass
class VerificationResult:
    passed: bool
    checked_ids: int = 0
    invalid_ids: list[str] = field(default_factory=list)
    checked_numbers: int = 0
    unverified_numbers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_ids": self.checked_ids,
            "invalid_ids": self.invalid_ids,
            "checked_numbers": self.checked_numbers,
            "unverified_numbers": self.unverified_numbers,
            "notes": self.notes,
        }


def _collect_ledger_text_and_numbers(
    tool_ledger: list[dict[str, Any]],
) -> tuple[str, set[float]]:
    """Flatten all tool outputs into searchable text and numeric values."""
    chunks: list[str] = []
    numbers: set[float] = set()

    def _walk(obj: Any) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, (int, float)):
            val = float(obj)
            numbers.add(val)
            numbers.add(abs(val))
            # Also store percentage-scaled version if it looks like a ratio
            if 0 < abs(val) < 10:
                numbers.add(abs(val) * 100.0)
        elif isinstance(obj, str):
            chunks.append(obj)
            for m in NUM_PATTERN.findall(obj):
                cleaned = m.replace("$", "").replace(",", "").replace("%", "")
                try:
                    val = float(cleaned)
                    numbers.add(val)
                    numbers.add(abs(val))
                except ValueError:
                    pass
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)
        elif isinstance(obj, dict):
            for v in obj.values():
                _walk(v)

    for entry in tool_ledger:
        _walk(entry.get("result"))
        chunks.append(json.dumps(entry.get("result"), default=str))

    return "\n".join(chunks), numbers


def _number_matches(val: float, ledger_nums: set[float]) -> bool:
    """Check if val matches any number in ledger_nums within rounding tolerance."""
    abs_val = abs(val)
    for ref in ledger_nums:
        tol = max(0.05, 0.005 * abs(ref))
        if abs(abs_val - abs(ref)) <= tol:
            return True
    return False


def verify_response(
    draft_text: str,
    tool_ledger: list[dict[str, Any]],
) -> VerificationResult:
    """Verify cited IDs and numeric figures in draft_text against tool_ledger."""
    if not tool_ledger:
        return VerificationResult(
            passed=True,
            notes=["No tool calls in ledger (e.g., refusal or clarification turn)."],
        )

    ledger_text, ledger_nums = _collect_ledger_text_and_numbers(tool_ledger)

    # 1. Verify all cited row_ids / change_event_ids exist in tool outputs
    cited_ids = sorted(set(ID_PATTERN.findall(draft_text)))
    invalid_ids = [cid for cid in cited_ids if cid not in ledger_text]

    # 2. Strip dates, times, and IDs before checking numeric figures
    scrubbed = ID_PATTERN.sub(" ", draft_text)
    scrubbed = DATE_PATTERN.sub(" ", scrubbed)
    scrubbed = TIME_PATTERN.sub(" ", scrubbed)
    # Strip markdown code blocks? Keep them, or check numbers in prose + tables
    raw_nums = NUM_PATTERN.findall(scrubbed)

    checked_numbers = 0
    unverified_numbers: list[str] = []
    seen_unverified: set[str] = set()

    for raw in raw_nums:
        cleaned = raw.replace("$", "").replace(",", "").replace("%", "")
        try:
            val = float(cleaned)
        except ValueError:
            continue
        # Ignore trivial small integers (list numbering, 0, 1, 2, 7 days, etc.)
        if val.is_integer() and 0 <= val <= 10 and "%" not in raw and "$" not in raw:
            continue
        checked_numbers += 1
        if not _number_matches(val, ledger_nums):
            if raw not in seen_unverified:
                seen_unverified.add(raw)
                unverified_numbers.append(raw)

    notes: list[str] = []
    if invalid_ids:
        notes.append(f"Invalid/uncited IDs detected: {invalid_ids}")
    if unverified_numbers:
        notes.append(f"Unverified figures not found in tool outputs: {unverified_numbers}")

    passed = (len(invalid_ids) == 0) and (len(unverified_numbers) == 0)
    return VerificationResult(
        passed=passed,
        checked_ids=len(cited_ids),
        invalid_ids=invalid_ids,
        checked_numbers=checked_numbers,
        unverified_numbers=unverified_numbers,
        notes=notes,
    )
