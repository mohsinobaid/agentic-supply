"""Scenario loader: reads a scenario folder, validates every row and reports problems as structured issues.

Nothing here guesses. A missing or unavailable source is reported as unavailable. A bad row is dropped and
reported. Two rows with the same key but different values are a CONFLICT: both are set aside and returned
separately so callers can evaluate each value, never silently pick one.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ValidationError

from .models import (
    BomLine,
    CapacityRecord,
    InventoryRecord,
    Lane,
    Order,
    ScenarioMeta,
    Shipment,
    Supplier,
)

# table name -> (file, model, natural key fields used for duplicate/conflict detection)
TABLES: dict[str, tuple[str, type[BaseModel], tuple[str, ...]]] = {
    "orders": ("orders.csv", Order, ("order_id",)),
    "bom": ("bom.csv", BomLine, ("product", "part")),
    "inventory": ("inventory.csv", InventoryRecord, ("site", "part")),
    "shipments": ("shipments.csv", Shipment, ("shipment_id",)),
    "capacity": ("capacity.csv", CapacityRecord, ("site", "date")),
    "suppliers": ("suppliers.csv", Supplier, ("supplier_id", "part")),
    "lanes": ("lanes.csv", Lane, ("lane_id",)),
}

# table name -> the site fields a user must be allowed to see for a row to load (tables without sites: all users)
SITE_FIELDS: dict[str, tuple[str, ...]] = {
    "orders": ("site",), "inventory": ("site",), "shipments": ("dest_site",), "capacity": ("site",),
    "lanes": ("from_site", "to_site"),
}

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "data" / "scenarios"


class ScenarioError(Exception):
    """The scenario itself (scenario.json) cannot be read; nothing can run."""


@dataclass(frozen=True)
class DataIssue:
    code: str  # MISSING_SOURCE | SOURCE_UNAVAILABLE | SCHEMA_ERROR | CONFLICT | DUPLICATE | ACCESS_SCOPED
    source: str
    detail: str
    record_ids: tuple[str, ...] = ()
    values: tuple[dict[str, Any], ...] = ()  # for CONFLICT: the differing fields of each record

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "source": self.source, "detail": self.detail}
        if self.record_ids:
            d["record_ids"] = list(self.record_ids)
        if self.values:
            d["values"] = list(self.values)
        return d


@dataclass
class TableResult:
    name: str
    available: bool
    rows: list[Any] = field(default_factory=list)
    issues: list[DataIssue] = field(default_factory=list)
    # key -> the differing rows that were set aside
    conflicts: dict[tuple, list[Any]] = field(default_factory=dict)


def _jsonable(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%dT%H:%M:%SZ")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def record_id(row: BaseModel) -> str:
    """The id a citation should use for a row."""
    for attr in ("record_id", "order_id", "shipment_id", "supplier_id", "lane_id"):
        if hasattr(row, attr):
            return getattr(row, attr)
    if isinstance(row, BomLine):
        return f"BOM:{row.product}/{row.part}"
    return repr(row)


class Scenario:
    """One scenario folder. Tables load lazily and are cached; faults can be injected per table."""

    def __init__(self, path: Path, faults: dict[str, str] | None = None, scope: Iterable[str] | None = None):
        self.path = Path(path)
        # Permission scope: the sites this session may see. None = all sites. Enforced here, as tables load,
        # so nothing downstream (engine, tools, model) ever receives an out-of-scope record.
        self.scope = frozenset(scope) if scope is not None else None
        meta_file = self.path / "scenario.json"
        if not meta_file.exists():
            raise ScenarioError(f"scenario.json not found in {self.path}")
        try:
            self.meta = ScenarioMeta.model_validate(json.loads(meta_file.read_text(encoding="utf-8")))
        except (ValidationError, json.JSONDecodeError) as e:
            raise ScenarioError(f"scenario.json invalid: {e}") from e
        self.faults = {**self.meta.faults, **(faults or {})}
        self._cache: dict[str, TableResult] = {}

    @classmethod
    def load(cls, name_or_path: str | Path, faults: dict[str, str] | None = None,
             scope: Iterable[str] | None = None) -> "Scenario":
        p = Path(name_or_path)
        if not p.is_dir():
            p = SCENARIOS_DIR / str(name_or_path)
        return cls(p, faults, scope)

    # --- convenience -------------------------------------------------------------------------
    @property
    def as_of(self) -> datetime:
        return self.meta.as_of

    @property
    def window_end(self) -> datetime:
        return self.meta.as_of + timedelta(hours=self.meta.policy.horizon_hours)

    def table(self, name: str) -> TableResult:
        if name not in self._cache:
            self._cache[name] = self._apply_scope(self._load_table(name))
        return self._cache[name]

    def _apply_scope(self, t: TableResult) -> TableResult:
        fields = SITE_FIELDS.get(t.name)
        if self.scope is None or not fields or not t.available:
            return t
        visible = lambda r: all(getattr(r, f) in self.scope for f in fields)
        hidden = [r for r in t.rows if not visible(r)]
        t.rows = [r for r in t.rows if visible(r)]
        for key in [k for k, rows in t.conflicts.items() if not any(visible(r) for r in rows)]:
            rows = t.conflicts.pop(key)
            hidden.extend(rows)
            rid = record_id(rows[0])  # its CONFLICT issue would reveal the hidden values, so drop it too
            t.issues = [i for i in t.issues if not (i.code == "CONFLICT" and rid in i.record_ids)]
        if hidden:
            sites = sorted({getattr(r, f) for r in hidden for f in fields} - self.scope)
            t.issues.append(DataIssue(
                "ACCESS_SCOPED", TABLES[t.name][0],
                f"{len(hidden)} record(s) for {', '.join(sites)} are outside this user's access and were not "
                "loaded; conclusions cover only the user's sites"))
        return t

    # --- loading -----------------------------------------------------------------------------
    def _load_table(self, name: str) -> TableResult:
        filename, model, key_fields = TABLES[name]
        fault = self.faults.get(name)
        if fault:
            return TableResult(name, False, issues=[DataIssue(
                "SOURCE_UNAVAILABLE", filename, f"source '{name}' is unavailable (injected fault: {fault})")])
        path = self.path / filename
        if not path.exists():
            return TableResult(name, False, issues=[DataIssue(
                "MISSING_SOURCE", filename, f"{filename} not found in scenario '{self.meta.scenario_id}'")])

        result = TableResult(name, True)
        parsed: list[BaseModel] = []
        with path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            missing_cols = set(model.model_fields) - set(reader.fieldnames or []) - _optional_fields(model)
            if missing_cols:
                return TableResult(name, False, issues=[DataIssue(
                    "SCHEMA_ERROR", filename, f"missing columns: {sorted(missing_cols)}")])
            for line_no, raw in enumerate(reader, start=2):
                try:
                    parsed.append(model.model_validate(raw))
                except ValidationError as e:
                    errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
                    result.issues.append(DataIssue(
                        "SCHEMA_ERROR", filename, f"line {line_no} rejected: {errs}",
                        record_ids=tuple(v for k, v in raw.items() if k in key_fields and v)))

        groups: dict[tuple, list[BaseModel]] = {}
        for row in parsed:
            groups.setdefault(tuple(getattr(row, k) for k in key_fields), []).append(row)
        for key, rows in groups.items():
            if len(rows) == 1:
                result.rows.append(rows[0])
                continue
            distinct = list({r.model_dump_json(): r for r in rows}.values())
            if len(distinct) == 1:
                result.rows.append(rows[0])
                result.issues.append(DataIssue(
                    "DUPLICATE", filename, f"{len(rows)} identical rows for key {key}; kept one",
                    record_ids=(record_id(rows[0]),)))
                continue
            diff_fields = [f for f in model.model_fields
                           if len({_jsonable(getattr(r, f)) for r in distinct}) > 1]
            result.conflicts[key] = distinct
            result.issues.append(DataIssue(
                "CONFLICT", filename,
                f"{len(distinct)} records for key {key} disagree on {diff_fields}; set aside, not guessed",
                record_ids=(record_id(distinct[0]),),
                values=tuple({f: _jsonable(getattr(r, f)) for f in diff_fields} for r in distinct)))
        return result


def _optional_fields(model: type[BaseModel]) -> set[str]:
    return {n for n, f in model.model_fields.items() if not f.is_required()}
