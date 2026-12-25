from __future__ import annotations

import logging

from alembic.autogenerate import comparators, renderers
from alembic.autogenerate.api import AutogenContext
from alembic.operations import ops
from sqlalchemy import CheckConstraint, Enum
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.sql.elements import conv

logger = logging.getLogger(__name__)


def _alembic_prefix(autogen_context: AutogenContext | None) -> str:
    if autogen_context is None:
        return "op."
    opts = getattr(autogen_context, "opts", None) or {}
    if "alembic_module_prefix" in opts:
        return opts["alembic_module_prefix"] or ""
    return "op."


def _render_constraint_name(
    autogen_context: AutogenContext | None,
    constraint_name: str | None,
) -> str:
    """Render a constraint name, wrapping ``conv`` names in ``op.f(...)`` so
    Alembic does not re-apply ``MetaData.naming_convention`` when the migration
    runs.
    """
    if isinstance(constraint_name, conv):
        return f"{_alembic_prefix(autogen_context)}f({str(constraint_name)!r})"
    return repr(constraint_name)


def _has_check_naming_convention(metadata) -> bool:
    naming_convention = getattr(metadata, "naming_convention", None)
    if not naming_convention:
        return False
    return "ck" in naming_convention or any(isinstance(key, type) and issubclass(CheckConstraint, key) for key in naming_convention)


def _render_create_check_constraint(
    autogen_context: AutogenContext | None,
    op: ops.CreateCheckConstraintOp,
) -> str:
    args = [
        _render_constraint_name(autogen_context, op.constraint_name),
        repr(op.table_name),
        repr(str(op.condition)),
    ]
    if op.schema:
        args.append(f"schema={op.schema!r}")
    kw = getattr(op, "kw", {}) or {}
    for key, value in sorted(kw.items()):
        args.append(f"{key}={value!r}")
    return f"{_alembic_prefix(autogen_context)}create_check_constraint({', '.join(args)})"


renderers._registry[(ops.CreateCheckConstraintOp, "default")] = _render_create_check_constraint


@comparators.dispatch_for("schema")
def compare_check_constraints(
    autogen_context: AutogenContext,
    upgrade_ops: ops.UpgradeOps,
    _schemas: list[str | None],
) -> None:
    if not autogen_context.opts.get("compare_check_constraints"):
        return

    inspector: Inspector = autogen_context.inspector
    target_metadata = autogen_context.metadata

    if target_metadata is None:
        return

    observed_schemas: set[str | None] = {table.schema for table in target_metadata.tables.values()}

    for schema_to_use in observed_schemas:

        model_constraints = _get_model_check_constraints(target_metadata, schema_to_use)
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
                constraint_name=constraint_info["name"],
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
                constraint_name=constraint_info["name"],
                table_name=table_name,
                condition=constraint_info["sqltext"],
                schema=schema_to_use,
            )
            drop_op = ops.DropConstraintOp(
                constraint_name=constraint_info["name"],
                table_name=table_name,
                type_="check",
                schema=schema_to_use,
                _reverse=create_op_for_reverse,
            )
            upgrade_ops.ops.append(drop_op)


def _get_model_check_constraints(metadata, schema: str | None) -> list[dict[str, str]]:
    constraints = []

    for table in metadata.tables.values():
        if table.schema != schema:
            continue

        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                if constraint.name is None:
                    raise ValueError(
                        f"Unnamed check constraint on table '{table.name}'. "
                        f"All check constraints must have a name for autogenerate support. "
                        f"Constraint: {constraint.sqltext}"
                    )

                if not _constraint_columns_exist_on_table(constraint, table):
                    if not _constraint_columns_exist_in_metadata(constraint, metadata):
                        raise ValueError(
                            f"Check constraint '{constraint.name}' on table '{table.name}' "
                            f"references columns that do not exist in any table. "
                            f"Constraint: {constraint.sqltext}"
                        )
                    continue

                sqltext = str(constraint.sqltext)
                constraints.append(
                    {
                        "table_name": table.name,
                        "name": constraint.name,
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
    wrap_conv = _has_check_naming_convention(metadata)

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

            constraint_name = conv(c["name"]) if wrap_conv and not isinstance(c["name"], conv) else c["name"]
            constraints.append(
                {
                    "table_name": table.name,
                    "name": constraint_name,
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
        if isinstance(constraint, CheckConstraint) and constraint.name is not None:
            constraint_names.add(constraint.name)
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
