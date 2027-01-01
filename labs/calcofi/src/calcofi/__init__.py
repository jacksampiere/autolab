"""Local, read-only access to CalCOFI observations."""

from calcofi.access import (
    KnownIssueWarning,
    coverage,
    datasets,
    issues,
    query,
    schema,
)

__all__ = [
    "KnownIssueWarning",
    "coverage",
    "datasets",
    "issues",
    "query",
    "schema",
]
