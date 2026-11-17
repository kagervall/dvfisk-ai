"""Shared code for the DVFisk datasets (SERS, and later NORS and KUL).

The dataset packages live under ``datasets/`` and depend on this package for
the API transport (:mod:`dvfisk.client`) and the SQLite plumbing
(:mod:`dvfisk.db`). Nothing in here knows what a sampling occasion is; that
belongs to each dataset.
"""
from __future__ import annotations

from .client import DVFiskClient, DVFiskError, DVFiskResponseError
from .db import (
    ApiError,
    InvalidFilter,
    NotFound,
    SchemaMismatch,
    ToolError,
    Unavailable,
    clamp,
    connect,
    data_root,
    data_version,
    dataset_data_dir,
    meta,
    repo_root,
    rows,
    utc_now,
)

__all__ = [
    "ApiError",
    "DVFiskClient",
    "DVFiskError",
    "DVFiskResponseError",
    "InvalidFilter",
    "NotFound",
    "SchemaMismatch",
    "ToolError",
    "Unavailable",
    "clamp",
    "connect",
    "data_root",
    "data_version",
    "dataset_data_dir",
    "meta",
    "repo_root",
    "rows",
    "utc_now",
]
