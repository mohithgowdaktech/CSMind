"""Governed metric definitions, and the compiler that turns a request into SQL.

The planner chooses metric and dimension names. This module owns the formulas,
joins and date arithmetic, so "revenue" means one thing in every answer and a
model cannot get a formula wrong.
"""
import calendar
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from insight import access


@dataclass(frozen=True)
class Metric:
    label: str
    source: str
    sql: str
    unit: str            # currency, percent or count
    meaning: str
    finance: bool = False
    additive: bool = False
    higher_is_better: bool = True


METRICS = {
    "revenue": Metric("Revenue", "sales", "SUM(revenue)", "currency", "Net sales after discounts, before refunds", additive=True),
    "units": Metric("Units sold", "sales", "SUM(quantity)", "count", "Units on completed orders", additive=True),
    "orders": Metric("Orders", "sales", "COUNT(DISTINCT order_id)", "count", "Completed orders"),
    "average_order_value": Metric("Average order value", "sales", "SUM(revenue)/COUNT(DISTINCT order_id)", "currency", "Revenue per completed order"),
    "discount_rate": Metric("Discount rate", "sales", "1.0-SUM(revenue)/SUM(gross_revenue)", "percent", "Share of list value given away", higher_is_better=False),
    "return_rate": Metric("Return rate", "sales", "1.0*SUM(returned_units)/SUM(quantity)", "percent",
                          "Units returned so far, as a share of units sold in the period", higher_is_better=False),
    "gross_profit": Metric("Gross profit", "sales", "SUM(revenue)-SUM(cost)", "currency", "Revenue less product cost", finance=True, additive=True),
    "gross_margin": Metric("Gross margin", "sales", "1.0-SUM(cost)/SUM(revenue)", "percent", "Gross profit as a share of revenue", finance=True),
    "returned_units": Metric("Returned units", "returns", "SUM(quantity)", "count", "Units returned in the period, whenever sold", additive=True, higher_is_better=False),
    "refunds": Metric("Refunds", "returns", "SUM(refund)", "currency", "Value refunded in the period", additive=True, higher_is_better=False),
    "out_of_stock_rate": Metric("Out-of-stock rate", "stock", "SUM(days_out_of_stock)/(7.0*COUNT(*))", "percent",
                                "Share of product-days with nothing on the shelf", higher_is_better=False),
    "revenue_target": Metric("Revenue target", "targets", "SUM(revenue_target)", "currency", "Planned revenue", additive=True),
}
ATTAINMENT = Metric("Target attainment", "targets", "", "percent", "Revenue as a share of target")
NAMES = (*METRICS, "target_attainment")
COMMON = ("month", "quarter", "region", "category")
DIMENSIONS = {
    "sales": (*COMMON, "store", "product", "supplier", "channel", "segment"),
    "returns": (*COMMON, "store", "product", "supplier", "channel", "segment", "return_reason"),
    "stock": (*COMMON, "store", "product", "supplier"),
    "targets": COMMON,
}
TIME = ("month", "quarter")
Dimension = Literal["month", "quarter", "region", "category", "store", "product", "supplier", "channel", "segment", "return_reason"]


def metric(name):
    return ATTAINMENT if name == "target_attainment" else METRICS[name]


class MetricQuery(BaseModel):
    """What the planner may ask for. Unknown fields and names are rejected."""
    model_config = ConfigDict(extra="forbid")
    metrics: list[Literal[NAMES]] = Field(min_length=1, max_length=4)
    dimensions: list[Dimension] = Field(default_factory=list, max_length=2)
    filters: dict[Dimension, list[str]] = Field(default_factory=dict)
    start: date
    end: date
    compare: Literal["none", "previous_period", "previous_year"] = "none"
    sort: Literal["desc", "asc", "largest_change"] = "desc"
    limit: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def coherent(self):
        if self.start > self.end:
            raise ValueError("start must not be after end")
        for source in self.sources():
            unsupported = [d for d in (*self.dimensions, *self.filters) if d not in DIMENSIONS[source]]
            if unsupported:
                raise ValueError(f"{', '.join(unsupported)} is not available for {source} metrics; use {', '.join(DIMENSIONS[source])}")
        return self

    def base_metrics(self):
        names = []
        for name in self.metrics:
            names += ["revenue", "revenue_target"] if name == "target_attainment" else [name]
        return list(dict.fromkeys(names))

    def sources(self):
        return list(dict.fromkeys(METRICS[name].source for name in self.base_metrics()))


_catalogues = {}


def catalogue(path, who):
    """Filter values and date coverage this principal can see in one snapshot."""
    key = (str(path), who.regions)
    if key not in _catalogues:
        if len(_catalogues) > 32:
            _catalogues.clear()
        with closing(access.restricted(path, who)) as db:
            _catalogues[key] = read_catalogue(db)
    return _catalogues[key]


def read_catalogue(db):
    values = {name: [r[0] for r in db.execute(f"SELECT DISTINCT {name} FROM sales ORDER BY 1")]
              for name in ("region", "category", "store", "product", "supplier", "channel", "segment")}
    values["return_reason"] = [r[0] for r in db.execute("SELECT DISTINCT return_reason FROM returns ORDER BY 1")]
    first, last = db.execute("SELECT MIN(date), MAX(date) FROM sales").fetchone()
    return {"values": values, "first": date.fromisoformat(first), "last": date.fromisoformat(last)}


def scope(path, who, question):
    """Regions and stores named in the question: (outside this principal's access, inside it).

    Checked before planning. Dropping an unknown store would answer a question
    about Sydney with the West total, which is worse than refusing.
    """
    if who.regions == access.REGIONS:
        return [], []
    with closing(access.trusted(path)) as db:
        places = {name: region for name, region in db.execute("SELECT store_name, region FROM stores")}
    places |= {f"{region}(?:ern)?": region for region in access.REGIONS}
    named = {(pattern.replace("(?:ern)?", ""), region) for pattern, region in places.items() if re.search(rf"\b{pattern}\b", question, re.I)}
    return sorted(n for n, r in named if r not in who.regions), sorted(n for n, r in named if r in who.regions)


def month_end(day):
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def add_months(day, count):
    index = day.year * 12 + day.month - 1 + count
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def comparison_window(start, end, compare):
    """The earlier window. Whole months move by months, so quarters line up."""
    if compare == "previous_year":
        shifted = add_months(end, -12)
        return add_months(start, -12), month_end(shifted) if end == month_end(end) else shifted
    if start.day == 1 and end == month_end(end):
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        return add_months(start, -months), start - timedelta(days=1)
    return start - (end - start) - timedelta(days=1), start - timedelta(days=1)


def compile_sql(source, names, query, start, end):
    dimensions = query.dimensions
    selected = [*dimensions, *(f"{METRICS[n].sql} AS {n}" for n in names)]
    where, params = ["date BETWEEN ? AND ?"], [start.isoformat(), end.isoformat()]
    for name, values in query.filters.items():
        where.append(f"{name} IN ({','.join('?' * len(values))})")
        params += values
    sql = f"SELECT {', '.join(selected)} FROM {source} WHERE {' AND '.join(where)}"
    if dimensions:
        sql += f" GROUP BY {', '.join(dimensions)}"
    return sql, params


def execute(db, query, who, known):
    """Run a metric query. Returns a table with its SQL, period and caveats."""
    hidden = [metric(n).label for n in query.metrics if metric(n).finance and not who.finance]
    if hidden:
        raise access.Denied(f"{', '.join(hidden)} is limited to the finance and executive role")
    filters = {}
    for name, values in query.filters.items():
        options = {v.lower(): v for v in known["values"].get(name, ())}
        if name == "region":
            outside = [v for v in values if v.title() in access.REGIONS and v.title() not in who.regions]
            if outside:
                raise access.Denied(f"Your access covers {who.scope}, not {', '.join(v.title() for v in outside)}")
        if name in TIME:
            raise access.QueryError(f"Use start and end instead of a {name} filter")
        missing = [v for v in values if v.lower() not in options]
        if missing or not values:
            raise access.QueryError(f"Unknown {name}: {', '.join(missing) or 'empty list'}")
        filters[name] = [options[v.lower()] for v in values]
    query = query.model_copy(update={"filters": filters})
    notes, start, end = [], max(query.start, known["first"]), min(query.end, known["last"])
    if start > end:
        raise access.QueryError(f"No data for that period. Data covers {known['first']} to {known['last']}")
    if end < query.end:
        notes.append(f"Data ends on {end}, so this period is incomplete.")
    previous = None
    if query.compare != "none":
        previous = comparison_window(start, end, query.compare)
        if previous[0] < known["first"]:
            notes.append(f"No comparison: data starts on {known['first']}.")
            previous = None

    statements = []

    def fetch(first, last):
        merged = {}
        for source in query.sources():
            names = [n for n in query.base_metrics() if METRICS[n].source == source]
            sql, params = compile_sql(source, names, query, first, last)
            statements.append({"sql": sql, "params": params})
            _, rows, truncated = access.run(db, sql, params)
            if truncated:
                notes.append(f"Only the first {access.MAX_ROWS} groups were read.")
            for row in rows:
                size = len(query.dimensions)
                merged.setdefault(tuple(row[:size]), {}).update(zip(names, row[size:]))
        for values in merged.values():
            if "target_attainment" in query.metrics:
                target = values.get("revenue_target")
                values["target_attainment"] = (values.get("revenue") or 0) / target if target else None
        return merged

    current = fetch(start, end)
    timed = any(d in TIME for d in query.dimensions)
    earlier = fetch(*previous) if previous and not timed else {}
    rows = []
    for key in sorted({**current, **earlier}, key=str):
        row = dict(zip(query.dimensions, key))
        for name in query.metrics:
            now, before = current.get(key, {}).get(name), earlier.get(key, {}).get(name)
            if metric(name).additive and earlier:     # absent group means zero sales, not unknown
                now, before = now or 0, before or 0
            row[name] = now
            if earlier:
                row[f"{name}_previous"] = before
                row[f"{name}_change"] = None if now is None or before is None else now - before
        rows.append(row)
    if not timed:
        lead = query.metrics[0]
        rank = f"{lead}_change" if earlier and query.dimensions else lead
        # "largest_change" puts the groups that moved with the overall direction first.
        rising = sum(r[rank] or 0 for r in rows) >= 0 if query.sort == "largest_change" else query.sort == "desc"
        rows.sort(key=lambda r: (r[rank] is None, (r[rank] or 0) * (-1 if rising else 1)))
    totals = {}
    for name in query.metrics:
        if metric(name).additive:
            totals[name] = [sum(r[name] or 0 for r in rows), sum(r.get(f"{name}_previous") or 0 for r in rows) if earlier else None]
    total = len(rows)
    ranking = None
    if query.dimensions and not timed:
        ranking = f"{'largest rise' if rising else 'largest fall'} first" if earlier else f"{'highest' if rising else 'lowest'} first"
        ranking = f"All {total} groups were ranked by {metric(query.metrics[0]).label.lower()}, {ranking}. The top {min(total, query.limit)} are listed."
    if total > query.limit:
        notes.append(f"Showing {query.limit} of {total} groups.")
    if all(row[name] is None for row in rows for name in query.metrics):
        raise access.QueryError("No matching records")
    return {"metrics": query.metrics, "dimensions": query.dimensions, "filters": filters, "rows": rows[:query.limit], "totals": totals, "ranking": ranking,
            "period": [start.isoformat(), end.isoformat()],
            "previous_period": [d.isoformat() for d in previous] if previous and earlier else None,
            "statements": statements, "notes": notes}
