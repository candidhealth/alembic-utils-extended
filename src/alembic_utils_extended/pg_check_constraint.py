from __future__ import annotations

import logging
from typing import Any

from alembic.autogenerate import comparators, renderers
from alembic.autogenerate.api import AutogenContext
from alembic.operations import ops
from sqlalchemy import CheckConstraint, Enum
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.sql.elements import TextClause

logger = logging.getLogger(__name__)


def _constraint_name_or_none(name: object) -> str | None:
    """Normalize SQLAlchemy constraint names, treating ``_NONE_NAME`` as ``None``."""
    return name if isinstance(name, str) else None


def _should_create_constraint(
    constraint: CheckConstraint,
    autogen_context: AutogenContext | None,
) -> bool:
    """Return False when SQLAlchemy's dialect rules suppress DDL emission.

    For example, ``Enum(..., native_enum=True, create_constraint=True)`` and
    ``Boolean(create_constraint=True)`` attach type-bound ``CheckConstraint``
    objects whose ``_create_rule`` returns ``False`` on PostgreSQL because
    PostgreSQL supports native enums and booleans. Similarly, constraints gated
    with ``.ddl_if(...)`` for another dialect are skipped.
    """
    if autogen_context is None:
        return True
    dialect = getattr(autogen_context, "dialect", None)
    if dialect is None:
        return True
    ddl_compiler = dialect.ddl_compiler(dialect, None)
    should_create = getattr(constraint, "_should_create_for_compiler", None)
    if should_create is not None:
        return bool(should_create(ddl_compiler))
    create_rule = getattr(constraint, "_create_rule", None)
    if create_rule is not None:
        return bool(create_rule(ddl_compiler))
    return True


def _render_check_constraint_condition(
    condition: Any,
    autogen_context: AutogenContext | None,
) -> str:
    """Render a check constraint condition as a standalone SQL expression string.

    Plain strings and unbound ``TextClause`` objects are returned verbatim so
    raw SQL (including ``%`` modulo / ``LIKE`` patterns and PostgreSQL type
    casts) is preserved as written. SQLAlchemy ``ColumnElement`` expressions
    and bound ``TextClause`` objects are compiled with ``literal_binds=True``
    and ``include_table=False`` via Alembic's ``render_ddl_sql_expr``,
    unescaping ``%%`` produced for pyformat DBAPIs (e.g. psycopg2) so the
    rendered migration string is not double-escaped on execution.
    """
    if isinstance(condition, TextClause) and not condition._bindparams:
        return str(condition)
    if not hasattr(condition, "compile"):
        return str(condition)

    migration_context = getattr(autogen_context, "migration_context", None)
    impl = getattr(migration_context, "impl", None)
    if impl is not None:
        sqltext: str = impl.render_ddl_sql_expr(condition)
        dialect = getattr(impl, "dialect", None)
        if dialect is not None and getattr(getattr(dialect, "identifier_preparer", None), "_double_percents", False):
            sqltext = sqltext.replace("%%", "%")
        return sqltext

    return str(condition.compile(compile_kwargs={"literal_binds": True, "include_table": False}))


def _render_create_check_constraint(
    autogen_context: AutogenContext | None,
    op: ops.CreateCheckConstraintOp,
) -> str:
    args = [
        repr(op.constraint_name),
        repr(op.table_name),
        repr(_render_check_constraint_condition(op.condition, autogen_context)),
    ]
    if op.schema:
        args.append(f"schema={op.schema!r}")
    kw = getattr(op, "kw", {}) or {}
    for key, value in sorted(kw.items()):
        args.append(f"{key}={value!r}")
    return f"op.create_check_constraint({', '.join(args)})"


renderers._registry[(ops.CreateCheckConstraintOp, "default")] = _render_create_check_constraint


@comparators.dispatch_for("schema")
def compare_check_constraints(
    autogen_context: AutogenContext,
    upgrade_ops: ops.UpgradeOps,
    _schemas: list[str | None],
) -> None:
    """Autogenerate check constraint diffs by identity ``(table_name, constraint_name)``.

    Expression changes under an existing constraint name are not detected; rename
    the constraint to emit a drop + create pair. Supports both raw SQL strings
    and SQLAlchemy expression-based check constraints (including named
    non-native ``Enum(..., native_enum=False, create_constraint=True)``).
    """
    if not autogen_context.opts.get("compare_check_constraints"):
        return

    inspector: Inspector = autogen_context.inspector
    target_metadata = autogen_context.metadata

    if target_metadata is None:
        return

    observed_schemas: set[str | None] = {table.schema for table in target_metadata.tables.values()}

    for schema_to_use in observed_schemas:

        model_constraints = _get_model_check_constraints(target_metadata, schema_to_use, autogen_context)
        db_constraints = _get_database_check_constraints(inspector, target_metadata, schema_to_use)

        model_constraint_names = {(c["table_name"], c["name"]) for c in model_constraints}
        db_constraint_names = {(c["table_name"], c["name"]) for c in db_constraints}

        constraints_to_create = model_constraint_names - db_constraint_names
        constraints_to_drop = db_constraint_names - model_constraint_names

        for table_name, constraint_name in constraints_to_create:
            constraint_info = next(c for c in model_constraints if c["table_name"] == table_name and c["name"] == constraint_name)
            logger.info(
                "Detected CreateCheckConstraintOp for %s.%s",
                table_name,
                constraint_name,
            )
            create_op = ops.CreateCheckConstraintOp(
                constraint_name=constraint_name,
                table_name=table_name,
                condition=constraint_info["sqltext"],
                schema=schema_to_use,
            )
            upgrade_ops.ops.append(create_op)

        for table_name, constraint_name in constraints_to_drop:
            constraint_info = next(c for c in db_constraints if c["table_name"] == table_name and c["name"] == constraint_name)
            logger.info(
                "Detected DropConstraintOp for %s.%s",
                table_name,
                constraint_name,
            )
            create_op_for_reverse = ops.CreateCheckConstraintOp(
                constraint_name=constraint_name,
                table_name=table_name,
                condition=constraint_info["sqltext"],
                schema=schema_to_use,
            )
            drop_op = ops.DropConstraintOp(
                constraint_name=constraint_name,
                table_name=table_name,
                type_="check",
                schema=schema_to_use,
                _reverse=create_op_for_reverse,
            )
            upgrade_ops.ops.append(drop_op)


def _get_model_check_constraints(
    metadata,
    schema: str | None,
    autogen_context: AutogenContext | None = None,
) -> list[dict[str, str]]:
    constraints = []

    for table in metadata.tables.values():
        if table.schema != schema:
            continue

        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                if not _should_create_constraint(constraint, autogen_context):
                    continue

                constraint_name = _constraint_name_or_none(constraint.name)
                if constraint_name is None:
                    if getattr(constraint, "_type_bound", False):
                        # Unnamed type-bound constraints (e.g. ``Enum("a", "b",
                        # native_enum=False, create_constraint=True)``) are auto-named
                        # ``{table}_{column}_check`` by PostgreSQL and ignored on the
                        # database side by ``_get_enum_constraint_names``.
                        continue
                    raise ValueError(
                        f"Unnamed check constraint on table '{table.name}'. "
                        f"All check constraints must have a name for autogenerate support. "
                        f"Constraint: {constraint.sqltext}"
                    )

                if not _constraint_columns_exist_on_table(constraint, table):
                    if not _constraint_columns_exist_in_metadata(constraint, metadata):
                        raise ValueError(
                            f"Check constraint '{constraint_name}' on table '{table.name}' "
                            f"references columns that do not exist in any table. "
                            f"Constraint: {constraint.sqltext}"
                        )
                    continue

                sqltext = _render_check_constraint_condition(constraint.sqltext, autogen_context)
                constraints.append(
                    {
                        "table_name": table.name,
                        "name": constraint_name,
                        "sqltext": sqltext,
                    }
                )

    return constraints


def _get_database_check_constraints(
    inspector: Inspector,
    metadata,
    schema: str | None,
) -> list[dict[str, str]]:
    constraints = []

    for table in metadata.tables.values():
        if table.schema != schema:
            continue

        enum_constraint_names = _get_enum_constraint_names(table)
        manual_constraint_names = _get_manual_check_constraint_names(table)

        try:
            db_constraints = inspector.get_check_constraints(table.name, schema=schema)
        except NotImplementedError:
            logger.warning("Database dialect does not support get_check_constraints. " "Check constraint autogenerate is not available.")
            return []
        # This may occur when the table is being generated in the current migration.
        except NoSuchTableError:
            continue

        for c in db_constraints:
            if c.get("name") is None:
                continue

            if c["name"] in enum_constraint_names and c["name"] not in manual_constraint_names:
                continue

            constraints.append(
                {
                    "table_name": table.name,
                    "name": c["name"],
                    "sqltext": c.get("sqltext", ""),
                }
            )

    return constraints


def _get_enum_constraint_names(table) -> set[str]:
    constraint_names = set()
    for column in table.columns:
        if isinstance(column.type, Enum) and not getattr(column.type, "native_enum", True):
            constraint_names.add(f"{table.name}_{column.name}_check")
    return constraint_names


def _get_manual_check_constraint_names(table) -> set[str]:
    constraint_names = set()
    for constraint in table.constraints:
        if isinstance(constraint, CheckConstraint):
            constraint_name = _constraint_name_or_none(constraint.name)
            if constraint_name is not None:
                constraint_names.add(constraint_name)
    return constraint_names


def _constraint_columns_exist_on_table(constraint: CheckConstraint, table) -> bool:
    table_column_names = {col.name for col in table.columns}
    constraint_columns = getattr(constraint, "columns", None)
    if constraint_columns is not None and len(constraint_columns) > 0:
        for col in constraint_columns:
            if col.name not in table_column_names:
                return False
    return True


def _constraint_columns_exist_in_metadata(constraint: CheckConstraint, metadata) -> bool:
    all_column_names: set[str] = set()
    for table in metadata.tables.values():
        for col in table.columns:
            all_column_names.add(col.name)

    constraint_columns = getattr(constraint, "columns", None)
    if constraint_columns is not None and len(constraint_columns) > 0:
        for col in constraint_columns:
            if col.name not in all_column_names:
                return False
    return True
