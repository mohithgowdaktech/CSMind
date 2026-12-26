"""Who may see what, enforced by the database engine rather than by prompts."""
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

REGIONS = ("North", "South", "East", "West")
MAX_ROWS = 200
QUERY_SECONDS = 3.0
FINANCE_COLUMNS = {"cost"}
VIEWS = {
    "sales": "mart_sales", "returns": "mart_returns", "stock": "mart_stock", "targets": "mart_targets",
}
FUNCTIONS = {"sum", "count", "avg", "min", "max", "round", "abs", "coalesce", "nullif", "substr", "lower", "upper",
             "like", "date", "strftime", "total", "ifnull", "iif", "length", "rank", "row_number", "lag"}


class Denied(Exception):
    """The principal may not see this. The message is safe to show."""


class QueryError(Exception):
    """The query could not run. The message is safe to return to the planner."""


@dataclass(frozen=True)
class Principal:
    user: str
    role: str
    regions: tuple = REGIONS
    finance: bool = False
    audit: bool = False

    @property
    def document_roles(self):
        return {"ALL", self.role}

    @property
    def scope(self):
        return "all regions" if self.regions == REGIONS else ", ".join(self.regions)


def principal(user, groups):
    """Map identity-provider groups to one role. No known group means no access."""
    groups = set(groups)
    if "executive" in groups:
        return Principal(user, "executive", finance=True)
    if "auditor" in groups:
        return Principal(user, "auditor", audit=True)
    if "analyst" in groups:
        return Principal(user, "analyst")
    regions = tuple(r for r in REGIONS if f"manager-{r.lower()}" in groups)
    if regions:
        return Principal(user, "manager", regions=regions)
    raise Denied("Your account has no role for this application")


def trusted(path):
    """Read-only connection for application code. Never runs generated SQL."""
    return sqlite3.connect(f"file:{str(path).replace(chr(92), '/')}?mode=ro&immutable=1", uri=True, check_same_thread=False)


def restricted(path, who):
    """A connection on which only this principal's rows and columns exist.

    Temporary views filter regions and omit finance columns. The authoriser
    then rejects every read that does not go through one of those views, every
    write, PRAGMA, ATTACH and any function outside the allow-list.

    SQLite names the innermost view *or CTE* as the source of a read, so
    ``WITH sales AS (SELECT cost FROM mart_sales) ...`` can pose as a view
    called "sales". Base tables are therefore readable only through a gate view
    whose random name changes on every connection.
    """
    db = trusted(path)
    gates = {f"gate_{secrets.token_hex(16)}": view for view in VIEWS}
    regions = ",".join(f"'{r}'" for r in who.regions if r in REGIONS) or "NULL"
    for gate, view in gates.items():
        table = VIEWS[view]
        columns = [c[1] for c in db.execute(f"PRAGMA main.table_info({table})") if who.finance or c[1] not in FINANCE_COLUMNS]
        db.execute(f"CREATE TEMP VIEW {gate} AS SELECT {','.join(columns)} FROM main.{table} WHERE region IN ({regions})")
        db.execute(f"CREATE TEMP VIEW {view} AS SELECT * FROM {gate}")

    def authorise(action, first, second, database, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            through_gate = source in gates and first == VIEWS[gates[source]]
            if first in VIEWS or first in gates or through_gate or not first:
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    db.set_authorizer(authorise)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 8000)
    db.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 5)
    return db


def check(sql):
    """Static checks on generated SQL. The authoriser is the actual boundary."""
    text = sql.strip().rstrip(";").strip()
    if not re.match(r"(select|with)\b", text, re.I) or ";" in text:
        raise QueryError("Only one SELECT statement is allowed")
    if re.search(r"mart_|gate_|sqlite_|\bmain\b|\btemp\b|--|/\*", text, re.I):
        raise QueryError("Query only the sales, returns, stock and targets views")
    return text


def run(db, sql, params=()):
    """Execute with a deadline and a row cap. Returns (columns, rows, truncated)."""
    deadline = time.monotonic() + QUERY_SECONDS
    db.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
    try:
        cursor = db.execute(sql, params)
        rows = cursor.fetchmany(MAX_ROWS + 1)
    except sqlite3.DatabaseError as exc:
        message = str(exc)
        if "interrupted" in message:
            raise QueryError("The query took too long") from exc
        if "prohibited" in message or "not authorized" in message:
            raise QueryError("The query reads something outside your access") from exc
        raise QueryError(message[:200]) from exc
    finally:
        db.set_progress_handler(None, 0)
    return [c[0] for c in cursor.description], [list(r) for r in rows[:MAX_ROWS]], len(rows) > MAX_ROWS
