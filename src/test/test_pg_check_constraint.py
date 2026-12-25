import enum

import pytest
from alembic.autogenerate.api import AutogenContext
from alembic.migration import MigrationContext
from alembic.operations import ops
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Enum,
    Integer,
    MetaData,
    String,
    Table,
    column,
    func,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from alembic_utils_extended.pg_check_constraint import (
    _constraint_columns_exist_in_metadata,
    _constraint_columns_exist_on_table,
    _get_enum_constraint_names,
    _get_model_check_constraints,
    _render_create_check_constraint,
)
from alembic_utils_extended.testbase import (
    TEST_VERSIONS_ROOT,
    run_alembic_command,
)


def test_create_check_constraint_revision(engine) -> None:
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_test_table_amount_positive"),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE test_table DROP CONSTRAINT ck_test_table_amount_positive"))

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "create_check",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_path = TEST_VERSIONS_ROOT / "1_create_check.py"

    with migration_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.create_check_constraint" in migration_contents
    assert "ck_test_table_amount_positive" in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )
    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_drop_check_constraint_revision(engine) -> None:
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE test_table ADD CONSTRAINT ck_test_table_extra " "CHECK (amount < 1000)"))

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "drop_check",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_path = TEST_VERSIONS_ROOT / "1_drop_check.py"

    with migration_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.drop_constraint" in migration_contents
    assert "ck_test_table_extra" in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )
    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_disabled_by_default(engine) -> None:
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_test_table_amount_positive"),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE test_table DROP CONSTRAINT ck_test_table_amount_positive"))

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "disabled",
        },
        target_metadata=metadata,
    )

    migration_path = TEST_VERSIONS_ROOT / "1_disabled.py"

    with migration_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.create_check_constraint" not in migration_contents


def test_unnamed_constraint_raises_error(engine) -> None:
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0"),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with pytest.raises(ValueError, match="Unnamed check constraint on table 'test_table'"):
        run_alembic_command(
            engine=engine,
            command="revision",
            command_kwargs={
                "autogenerate": True,
                "rev_id": "1",
                "message": "unnamed",
            },
            target_metadata=metadata,
            compare_check_constraints=True,
        )


def test_dev_schema_compared(engine) -> None:
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_test_table_amount_positive"),
        schema="DEV",
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text('ALTER TABLE "DEV".test_table DROP CONSTRAINT ck_test_table_amount_positive'))

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "dev_schema",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_path = TEST_VERSIONS_ROOT / "1_dev_schema.py"

    with migration_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.create_check_constraint" in migration_contents
    assert "ck_test_table_amount_positive" in migration_contents


def test_renderer_includes_schema_and_kwargs() -> None:
    op = ops.CreateCheckConstraintOp(
        constraint_name="ck_test",
        table_name="test_table",
        condition="amount >= 0",
        schema="myschema",
    )
    op.kw = {"postgresql_not_valid": True}

    rendered = _render_create_check_constraint(None, op)

    assert "schema='myschema'" in rendered
    assert "postgresql_not_valid=True" in rendered


def test_constraint_with_missing_columns_skipped() -> None:
    metadata = MetaData()
    parent_table = Table(
        "parent_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_column", Integer),
    )
    child_table = Table(
        "child_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("child_column", Integer),
    )

    constraint_on_parent = CheckConstraint(
        parent_table.c.parent_column > 0,
        name="ck_parent_column_positive",
    )

    assert _constraint_columns_exist_on_table(constraint_on_parent, parent_table) is True
    assert _constraint_columns_exist_on_table(constraint_on_parent, child_table) is False


def test_constraint_columns_exist_in_metadata() -> None:
    metadata = MetaData()
    parent_table = Table(
        "parent_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_column", Integer),
    )
    Table(
        "child_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("child_column", Integer),
    )

    constraint_on_parent = CheckConstraint(
        parent_table.c.parent_column > 0,
        name="ck_parent_column_positive",
    )

    assert _constraint_columns_exist_in_metadata(constraint_on_parent, metadata) is True

    orphan_metadata = MetaData()
    Table(
        "orphan_table",
        orphan_metadata,
        Column("id", Integer, primary_key=True),
        Column("other_column", Integer),
    )

    assert _constraint_columns_exist_in_metadata(constraint_on_parent, orphan_metadata) is False


def test_constraint_referencing_nonexistent_column_raises_error() -> None:
    from alembic_utils_extended.pg_check_constraint import (
        _get_model_check_constraints,
    )

    source_metadata = MetaData()
    source_table = Table(
        "source_table",
        source_metadata,
        Column("id", Integer, primary_key=True),
        Column("source_column", Integer),
    )

    target_metadata = MetaData()
    target_table = Table(
        "target_table",
        target_metadata,
        Column("id", Integer, primary_key=True),
        Column("different_column", Integer),
    )
    target_table.append_constraint(
        CheckConstraint(
            source_table.c.source_column > 0,
            name="ck_nonexistent_column",
        )
    )

    with pytest.raises(ValueError, match="references columns that do not exist in any table"):
        _get_model_check_constraints(target_metadata, None)


def test_get_enum_constraint_names_with_non_native_enum() -> None:
    metadata = MetaData()
    table = Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "status",
            Enum("active", "inactive", native_enum=False),
        ),
    )

    enum_names = _get_enum_constraint_names(table)

    assert "test_table_status_check" in enum_names


def test_get_enum_constraint_names_with_native_enum() -> None:
    metadata = MetaData()
    table = Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "status",
            Enum("active", "inactive", native_enum=True),
        ),
    )

    enum_names = _get_enum_constraint_names(table)

    assert len(enum_names) == 0


def test_manual_constraint_with_enum_name_not_filtered(engine) -> None:
    metadata = MetaData()
    table = Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "source",
            Enum("val1", "val2", native_enum=False),
        ),
        CheckConstraint("source ~ '^[^#]+$'", name="test_table_source_check"),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE test_table DROP CONSTRAINT IF EXISTS test_table_source_check"))
        connection.execute(text("ALTER TABLE test_table ADD CONSTRAINT test_table_source_check CHECK (source ~ '^[^#]+$')"))

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "no_change",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_path = TEST_VERSIONS_ROOT / "1_no_change.py"

    with migration_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "test_table_source_check" not in migration_contents
    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents


def test_table_not_in_database_does_not_error(engine) -> None:
    metadata = MetaData()
    Table(
        "new_table_not_in_db",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_new_table_amount_positive"),
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "new_table",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )


class _Avatar(enum.Enum):
    AVATAR_01 = "avatar_01"
    AVATAR_02 = "avatar_02"
    SPECIAL = "100% don't"


def test_expression_check_constraints_compile_valid_sql(engine) -> None:
    metadata = MetaData()
    table = Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("price", Integer, nullable=False),
        Column("order", Integer, nullable=False),
        Column("name", String(100), nullable=False),
        CheckConstraint(column("price") >= 0, name="ck_price_non_neg"),
        schema="DEV",
    )
    table.append_constraint(CheckConstraint(table.c.price <= 100, name="ck_price_max"))
    table.append_constraint(CheckConstraint(func.length(table.c.name) > 0, name="ck_name_non_empty"))
    table.append_constraint(CheckConstraint(table.c.order > 0, name="ck_order_positive"))
    table.append_constraint(CheckConstraint(table.c.price % 2 == 0, name="ck_price_even"))
    table.append_constraint(CheckConstraint(table.c.name.like("%ok%"), name="ck_name_like"))

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        for name in (
            "ck_price_non_neg",
            "ck_price_max",
            "ck_name_non_empty",
            "ck_order_positive",
            "ck_price_even",
            "ck_name_like",
        ):
            connection.execute(text(f'ALTER TABLE "DEV".users DROP CONSTRAINT {name}'))

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "expr_checks",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_expr_checks.py").read_text()

    assert ":price_" not in migration_contents
    assert ":order_" not in migration_contents
    assert ":name_" not in migration_contents
    assert "DEV.users." not in migration_contents
    assert '"DEV".users.' not in migration_contents
    assert "%%" not in migration_contents
    assert "'price >= 0'" in migration_contents
    assert "'price <= 100'" in migration_contents
    assert "'length(name) > 0'" in migration_contents
    assert "'\"order\" > 0'" in migration_contents
    assert "'price % 2 = 0'" in migration_contents
    assert "\"name LIKE '%ok%'\"" in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )

    # Verify alembic check reports no drift after upgrade
    run_alembic_command(
        engine=engine,
        command="check",
        command_kwargs={},
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    # Verify PostgreSQL actually enforces the compiled constraints (including % and LIKE)
    with engine.begin() as connection:
        connection.execute(text('INSERT INTO "DEV".users (id, price, "order", name) VALUES (1, 10, 1, \'my_ok_name\')'))

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text('INSERT INTO "DEV".users (id, price, "order", name) VALUES (2, 11, 1, \'my_ok_name\')'))

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text('INSERT INTO "DEV".users (id, price, "order", name) VALUES (3, 10, 1, \'bad_name\')'))

    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_non_native_enum_create_constraint_revision(engine) -> None:
    metadata = MetaData()
    Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column(
            "avatar",
            Enum(
                _Avatar,
                length=255,
                native_enum=False,
                create_constraint=True,
                validate_strings=True,
                values_callable=lambda e: [x.value for x in e],
            ),
            nullable=False,
        ),
        schema="DEV",
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        connection.execute(text('ALTER TABLE "DEV".users DROP CONSTRAINT _avatar'))

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "enum_check",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_enum_check.py").read_text()

    assert "__[POSTCOMPILE_" not in migration_contents
    assert "DEV.users." not in migration_contents
    assert '"DEV".users.' not in migration_contents
    assert "%%" not in migration_contents
    assert "op.create_check_constraint" in migration_contents
    assert "avatar IN ('avatar_01', 'avatar_02', '100% don''t')" in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )

    run_alembic_command(
        engine=engine,
        command="check",
        command_kwargs={},
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    with engine.begin() as connection:
        connection.execute(text("INSERT INTO \"DEV\".users (id, avatar) VALUES (1, '100% don''t')"))

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO \"DEV\".users (id, avatar) VALUES (2, 'invalid')"))

    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_unnamed_non_native_enum_create_constraint_ignored(engine) -> None:
    metadata = MetaData()
    Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("status", Enum("active", "inactive", native_enum=False, create_constraint=True)),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "unnamed_enum",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_unnamed_enum.py").read_text()

    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents
    assert "NONE_NAME" not in migration_contents


def test_native_enum_and_boolean_create_constraint_skipped(engine) -> None:
    metadata = MetaData()
    Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("avatar", Enum(_Avatar, native_enum=True, create_constraint=True)),
        Column("is_active", Boolean(create_constraint=True, name="ck_users_is_active_bool")),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "native_types",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_native_types.py").read_text()

    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents


def test_raw_text_clause_with_percent_and_cast_preserved(engine) -> None:
    metadata = MetaData()
    Table(
        "items",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer, nullable=False),
        Column("code", String(50), nullable=False),
        CheckConstraint("amount % 2 = 0", name="ck_items_amount_even"),
        CheckConstraint("code LIKE '%abc%'", name="ck_items_code_like"),
        CheckConstraint("code::text != ''", name="ck_items_code_non_empty"),
    )

    with engine.begin() as connection:
        metadata.create_all(connection)

    with engine.begin() as connection:
        for name in ("ck_items_amount_even", "ck_items_code_like", "ck_items_code_non_empty"):
            connection.execute(text(f"ALTER TABLE items DROP CONSTRAINT {name}"))

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "raw_text_checks",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_raw_text_checks.py").read_text()

    assert "%%" not in migration_contents
    assert "'amount % 2 = 0'" in migration_contents
    assert "\"code LIKE '%abc%'\"" in migration_contents
    assert "\"code::text != ''\"" in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )

    with engine.begin() as connection:
        connection.execute(text("INSERT INTO items (id, amount, code) VALUES (1, 4, 'x_abc_y')"))

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO items (id, amount, code) VALUES (2, 3, 'x_abc_y')"))

    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_renderer_compiles_expression_condition() -> None:
    dialect = postgresql.dialect()
    mc = MigrationContext.configure(dialect=dialect)
    ac = AutogenContext(mc)

    metadata = MetaData()
    table = Table(
        "users",
        metadata,
        Column("price", Integer),
        schema="myschema",
    )

    op = ops.CreateCheckConstraintOp(
        constraint_name="ck_price_non_neg",
        table_name="users",
        condition=table.c.price >= 0,
        schema="myschema",
    )

    rendered_with_ctx = _render_create_check_constraint(ac, op)
    rendered_without_ctx = _render_create_check_constraint(None, op)

    assert rendered_with_ctx == "op.create_check_constraint('ck_price_non_neg', 'users', 'price >= 0', schema='myschema')"
    assert rendered_without_ctx == "op.create_check_constraint('ck_price_non_neg', 'users', 'price >= 0', schema='myschema')"


def test_ddl_if_other_dialect_skipped() -> None:
    ck = CheckConstraint("amount > 0", name="ck_sqlite_only")
    if not hasattr(ck, "ddl_if"):
        pytest.skip("ddl_if requires SQLAlchemy 2.0+")

    metadata = MetaData()
    Table(
        "items",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        ck.ddl_if(dialect="sqlite"),
        CheckConstraint("amount >= 0", name="ck_pg_only").ddl_if(dialect="postgresql"),
    )

    dialect = postgresql.dialect()
    mc = MigrationContext.configure(dialect=dialect)
    ac = AutogenContext(mc)

    constraints = _get_model_check_constraints(metadata, None, ac)
    names = {c["name"] for c in constraints}
    assert names == {"ck_pg_only"}
