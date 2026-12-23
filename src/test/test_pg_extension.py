import pytest
from sqlalchemy import text
from sqlalchemy.exc import InternalError

from alembic_utils_extended.pg_extension import PGExtension
from alembic_utils_extended.replaceable_entity import register_entities
from alembic_utils_extended.testbase import (
    TEST_VERSIONS_ROOT,
    run_alembic_command,
)

TEST_EXT = PGExtension(schema="public", signature="uuid-ossp")


def test_create_revision(engine) -> None:
    register_entities([TEST_EXT], entity_types=[PGExtension])

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "create"},
    )

    migration_create_path = TEST_VERSIONS_ROOT / "1_create.py"

    with migration_create_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.create_entity" in migration_contents
    assert "op.drop_entity" in migration_contents
    assert "op.replace_entity" not in migration_contents
    assert "from alembic_utils_extended.pg_extension import PGExtension" in migration_contents

    # Execute upgrade
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    # Execute Downgrade
    run_alembic_command(engine=engine, command="downgrade", command_kwargs={"revision": "base"})


def test_create_or_replace_raises():
    with pytest.raises(NotImplementedError):
        TEST_EXT.to_sql_statement_create_or_replace()


def test_update_is_unreachable(engine, execute_all) -> None:
    # Updates are not possible. The only parameter that may change is
    # schema, and that will result in a drop and create due to schema
    # scoping assumptions made for all other entities

    # Create the view outside of a revision
    with engine.begin() as connection:
        execute_all(connection, TEST_EXT.to_sql_statement_create())

    UPDATED_TEST_EXT = PGExtension("DEV", TEST_EXT.signature)

    register_entities([UPDATED_TEST_EXT], schemas=["public", "DEV"], entity_types=[PGExtension])

    # Autogenerate a new migration
    # It should detect the change we made and produce a "replace_function" statement
    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "2", "message": "replace"},
    )

    migration_replace_path = TEST_VERSIONS_ROOT / "2_replace.py"

    with migration_replace_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.replace_entity" not in migration_contents
    assert "from alembic_utils_extended.pg_extension import PGExtension" in migration_contents


def test_noop_revision(engine, execute_all) -> None:
    # Create the view outside of a revision
    with engine.begin() as connection:
        execute_all(connection, TEST_EXT.to_sql_statement_create())

    register_entities([TEST_EXT], entity_types=[PGExtension])

    # Create a third migration without making changes.
    # This should result in no create, drop or replace statements
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "3", "message": "do_nothing"},
    )
    migration_do_nothing_path = TEST_VERSIONS_ROOT / "3_do_nothing.py"

    with migration_do_nothing_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.create_entity" not in migration_contents
    assert "op.drop_entity" not in migration_contents
    assert "op.replace_entity" not in migration_contents
    assert "from alembic_utils_extended" not in migration_contents

    # Execute upgrade
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    # Execute Downgrade
    run_alembic_command(engine=engine, command="downgrade", command_kwargs={"revision": "base"})


def test_drop_revision(engine, execute_all) -> None:
    # Register no functions locally
    register_entities([], entity_types=[PGExtension])

    # Manually create a SQL function
    with engine.begin() as connection:
        execute_all(connection, TEST_EXT.to_sql_statement_create())

    output = run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "drop"},
    )

    migration_create_path = TEST_VERSIONS_ROOT / "1_drop.py"

    with migration_create_path.open() as migration_file:
        migration_contents = migration_file.read()

    assert "op.drop_entity" in migration_contents
    assert "op.create_entity" in migration_contents
    assert "from alembic_utils_extended" in migration_contents
    assert migration_contents.index("op.drop_entity") < migration_contents.index("op.create_entity")

    # Execute upgrade
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    # Execute Downgrade
    run_alembic_command(engine=engine, command="downgrade", command_kwargs={"revision": "base"})


def test_sql_statements() -> None:
    create_stmts = [str(stmt) for stmt in TEST_EXT.to_sql_statement_create()]
    assert create_stmts == ['CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA "public";']

    dev_ext = PGExtension(schema="DEV", signature="uuid-ossp")
    assert [str(stmt) for stmt in dev_ext.to_sql_statement_create()] == ['CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA "DEV";']

    drop_stmts = [str(stmt) for stmt in TEST_EXT.to_sql_statement_drop()]
    assert drop_stmts == ['DROP EXTENSION IF EXISTS "uuid-ossp"']

    drop_cascade_stmts = [str(stmt) for stmt in TEST_EXT.to_sql_statement_drop(cascade=True)]
    assert drop_cascade_stmts == ['DROP EXTENSION IF EXISTS "uuid-ossp" CASCADE']


def test_create_is_idempotent_when_extension_already_exists(engine, sess) -> None:
    register_entities([TEST_EXT], entity_types=[PGExtension])

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "create"},
    )

    # Pre-install the extension outside Alembic (e.g. managed Postgres provider or template DB)
    with engine.begin() as connection:
        connection.execute(text('CREATE EXTENSION "uuid-ossp" WITH SCHEMA "public";'))

    # Upgrade must succeed without raising DuplicateObject
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})

    db_exts = PGExtension.from_database(sess, "public")
    assert any(ext.signature == TEST_EXT.signature for ext in db_exts)

    # Subsequent autogenerate check detects no remaining diff
    run_alembic_command(engine=engine, command="check", command_kwargs={})


def test_drop_is_idempotent_when_extension_already_absent(engine, sess) -> None:
    register_entities([TEST_EXT], entity_types=[PGExtension])

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "create"},
    )

    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})

    # Drop the extension outside Alembic before downgrade
    with engine.begin() as connection:
        connection.execute(text('DROP EXTENSION "uuid-ossp";'))

    # Downgrade must succeed without raising UndefinedObject
    run_alembic_command(engine=engine, command="downgrade", command_kwargs={"revision": "base"})

    db_exts = PGExtension.from_database(sess, "public")
    assert all(ext.signature != TEST_EXT.signature for ext in db_exts)


def test_drop_if_exists_still_respects_restrict(engine, sess, execute_all) -> None:
    with engine.begin() as connection:
        execute_all(connection, TEST_EXT.to_sql_statement_create())
        connection.execute(text("CREATE TABLE ext_dep_test (id uuid DEFAULT public.uuid_generate_v4());"))

    with pytest.raises(InternalError):
        with engine.begin() as connection:
            execute_all(connection, TEST_EXT.to_sql_statement_drop(cascade=False))

    with engine.begin() as connection:
        execute_all(connection, TEST_EXT.to_sql_statement_drop(cascade=True))

    db_exts = PGExtension.from_database(sess, "public")
    assert all(ext.signature != TEST_EXT.signature for ext in db_exts)
