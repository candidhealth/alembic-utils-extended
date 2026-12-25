import pytest
from alembic.operations import ops
from sqlalchemy import (
    CheckConstraint,
    Column,
    Enum,
    Integer,
    MetaData,
    Table,
    text,
)

from alembic_utils_extended.pg_check_constraint import (
    _constraint_columns_exist_in_metadata,
    _constraint_columns_exist_on_table,
    _get_enum_constraint_names,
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

    migration_contents = (TEST_VERSIONS_ROOT / "1_new_table.py").read_text()
    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents


def test_new_table_with_check_constraints_no_duplicate_ops(engine) -> None:
    metadata = MetaData()
    Table(
        "orders",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        Column("qty", Integer),
        CheckConstraint("amount >= 0", name="ck_orders_amount_positive"),
        CheckConstraint("qty > 0", name="ck_orders_qty_positive"),
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "create_orders",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_create_orders.py").read_text()
    assert "op.create_table" in migration_contents
    assert "ck_orders_amount_positive" in migration_contents
    assert "ck_orders_qty_positive" in migration_contents
    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )
    with engine.connect() as connection:
        reflected = {
            c["name"]
            for c in connection.execute(
                text("SELECT conname AS name FROM pg_constraint WHERE conrelid = 'orders'::regclass AND contype = 'c'")
            ).mappings()
        }
        assert reflected == {"ck_orders_amount_positive", "ck_orders_qty_positive"}

    run_alembic_command(
        engine=engine,
        command="check",
        command_kwargs={},
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )
    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_new_table_in_custom_schema_no_duplicate_ops(engine) -> None:
    metadata = MetaData()
    Table(
        "dev_orders",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_dev_orders_amount_positive"),
        schema="DEV",
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "create_dev_orders",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_create_dev_orders.py").read_text()
    assert "op.create_table" in migration_contents
    assert "ck_dev_orders_amount_positive" in migration_contents
    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )
    with engine.connect() as connection:
        reflected = {
            c["name"]
            for c in connection.execute(
                text("SELECT conname AS name FROM pg_constraint WHERE conrelid = '\"DEV\".dev_orders'::regclass AND contype = 'c'")
            ).mappings()
        }
        assert reflected == {"ck_dev_orders_amount_positive"}

    run_alembic_command(
        engine=engine,
        command="check",
        command_kwargs={},
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )
    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_new_table_and_existing_table_mixed_migration(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE existing_orders (id integer PRIMARY KEY, amount integer)"))

    metadata = MetaData()
    Table(
        "existing_orders",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_existing_orders_amount_positive"),
    )
    Table(
        "new_orders",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_new_orders_amount_positive"),
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "mixed_orders",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_mixed_orders.py").read_text()
    assert "op.create_table" in migration_contents
    assert "op.create_check_constraint('ck_existing_orders_amount_positive'" in migration_contents
    assert "op.create_check_constraint('ck_new_orders_amount_positive'" not in migration_contents
    assert "op.drop_constraint('ck_new_orders_amount_positive'" not in migration_contents

    run_alembic_command(
        engine=engine,
        command="upgrade",
        command_kwargs={"revision": "head"},
        target_metadata=metadata,
    )
    with engine.connect() as connection:
        existing_reflected = {
            c["name"]
            for c in connection.execute(
                text("SELECT conname AS name FROM pg_constraint WHERE conrelid = 'existing_orders'::regclass AND contype = 'c'")
            ).mappings()
        }
        new_reflected = {
            c["name"]
            for c in connection.execute(
                text("SELECT conname AS name FROM pg_constraint WHERE conrelid = 'new_orders'::regclass AND contype = 'c'")
            ).mappings()
        }
        assert existing_reflected == {"ck_existing_orders_amount_positive"}
        assert new_reflected == {"ck_new_orders_amount_positive"}

    run_alembic_command(
        engine=engine,
        command="check",
        command_kwargs={},
        target_metadata=metadata,
        compare_check_constraints=True,
        compare_tables=True,
    )
    run_alembic_command(
        engine=engine,
        command="downgrade",
        command_kwargs={"revision": "base"},
        target_metadata=metadata,
    )


def test_new_table_in_nonexistent_schema_does_not_error(engine) -> None:
    metadata = MetaData()
    Table(
        "future_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0", name="ck_future_table_amount_positive"),
        schema="nonexistent_schema",
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "nonexistent_schema",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_nonexistent_schema.py").read_text()
    assert "op.create_check_constraint" not in migration_contents
    assert "op.drop_constraint" not in migration_contents


def test_check_constraint_ordering_is_deterministic(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE tbl_b (id integer PRIMARY KEY, a integer, b integer)"))
        connection.execute(text("CREATE TABLE tbl_a (id integer PRIMARY KEY, a integer)"))
        connection.execute(text('CREATE TABLE "DEV".tbl_dev (id integer PRIMARY KEY, a integer)'))
        connection.execute(text("ALTER TABLE tbl_b ADD CONSTRAINT ck_z_drop CHECK (a > 0)"))
        connection.execute(text("ALTER TABLE tbl_a ADD CONSTRAINT ck_a_drop CHECK (a > 0)"))

    metadata = MetaData()
    Table(
        "tbl_b",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("a", Integer),
        Column("b", Integer),
        CheckConstraint("b > 0", name="ck_b_second"),
        CheckConstraint("a > 0", name="ck_b_first"),
    )
    Table(
        "tbl_a",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("a", Integer),
        CheckConstraint("a > 0", name="ck_a_only"),
    )
    Table(
        "tbl_dev",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("a", Integer),
        CheckConstraint("a > 0", name="ck_dev_only"),
        schema="DEV",
    )

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={
            "autogenerate": True,
            "rev_id": "1",
            "message": "ordered_checks",
        },
        target_metadata=metadata,
        compare_check_constraints=True,
    )

    migration_contents = (TEST_VERSIONS_ROOT / "1_ordered_checks.py").read_text()
    upgrade_section = migration_contents.split("def downgrade()")[0]

    drop_a_pos = upgrade_section.index("op.drop_constraint('ck_a_drop'")
    drop_z_pos = upgrade_section.index("op.drop_constraint('ck_z_drop'")
    assert drop_a_pos < drop_z_pos

    create_a_pos = upgrade_section.index("op.create_check_constraint('ck_a_only'")
    create_b_first_pos = upgrade_section.index("op.create_check_constraint('ck_b_first'")
    create_b_second_pos = upgrade_section.index("op.create_check_constraint('ck_b_second'")
    create_dev_pos = upgrade_section.index("op.create_check_constraint('ck_dev_only'")
    assert create_a_pos < create_b_first_pos < create_b_second_pos < create_dev_pos


def test_new_table_with_unnamed_check_constraint_raises_error(engine) -> None:
    metadata = MetaData()
    Table(
        "brand_new_unnamed",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", Integer),
        CheckConstraint("amount >= 0"),
    )

    with pytest.raises(ValueError, match="Unnamed check constraint on table 'brand_new_unnamed'"):
        run_alembic_command(
            engine=engine,
            command="revision",
            command_kwargs={
                "autogenerate": True,
                "rev_id": "1",
                "message": "new_unnamed",
            },
            target_metadata=metadata,
            compare_check_constraints=True,
            compare_tables=True,
        )
