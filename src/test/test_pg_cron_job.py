from typing import Generator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError

from alembic_utils_extended.pg_cron_job import PGCronJob
from alembic_utils_extended.replaceable_entity import register_entities
from alembic_utils_extended.testbase import (
    TEST_VERSIONS_ROOT,
    run_alembic_command,
)

TEST_JOB = PGCronJob(
    signature="nightly_cleanup",
    schedule="0 0 * * *",
    command="delete from public.some_tab where created_at < now() - interval '30 days'",
    database="alem_db",
    username="alem_user",
)


def test_identity_ignores_everything_but_signature() -> None:
    same_name_different_schedule = PGCronJob(
        signature=TEST_JOB.signature,
        schedule="0 1 * * *",
        command="select 1",
        database="other_db",
        username="other_user",
    )
    assert TEST_JOB.identity == same_name_different_schedule.identity
    assert TEST_JOB.identity == "PGCronJob: nightly_cleanup"


def test_definition_changes_when_any_field_changes() -> None:
    base_definition = TEST_JOB.definition

    assert (
        PGCronJob(
            signature=TEST_JOB.signature,
            schedule="0 1 * * *",
            command=TEST_JOB.command,
            database=TEST_JOB.database,
            username=TEST_JOB.username,
        ).definition
        != base_definition
    )

    assert (
        PGCronJob(
            signature=TEST_JOB.signature,
            schedule=TEST_JOB.schedule,
            command=TEST_JOB.command,
            database=TEST_JOB.database,
            username=TEST_JOB.username,
            active=False,
        ).definition
        != base_definition
    )


def test_to_sql_statement_create_or_replace_calls_schedule_in_database() -> None:
    (stmt,) = TEST_JOB.to_sql_statement_create_or_replace()
    rendered = str(stmt)
    assert "cron.schedule_in_database" in rendered
    bound = stmt.compile().params
    assert bound == {
        "job_name": "nightly_cleanup",
        "schedule": "0 0 * * *",
        "command": TEST_JOB.command,
        "database": "alem_db",
        "username": "alem_user",
        "active": True,
    }


def test_to_sql_statement_drop_calls_unschedule() -> None:
    (stmt,) = TEST_JOB.to_sql_statement_drop()
    rendered = str(stmt)
    assert "cron.unschedule" in rendered
    assert stmt.compile().params == {"job_name": "nightly_cleanup"}


def test_render_self_for_migration_round_trips_through_repr() -> None:
    job_with_quoted_command = PGCronJob(
        signature="quoted_command_job",
        schedule="* * * * *",
        command="select 'it''s fine'",
        database="alem_db",
        username="alem_user",
    )
    rendered = job_with_quoted_command.render_self_for_migration()
    namespace: dict[str, object] = {"PGCronJob": PGCronJob}
    exec(rendered, namespace)  # noqa: S102
    var_name = job_with_quoted_command.to_variable_name()
    reconstructed = namespace[var_name]
    assert isinstance(reconstructed, PGCronJob)
    assert reconstructed.identity == job_with_quoted_command.identity
    assert reconstructed.command == job_with_quoted_command.command


def test_render_self_for_migration_omit_definition_still_identifies_job() -> None:
    rendered = TEST_JOB.render_self_for_migration(omit_definition=True)
    assert "nightly_cleanup" in rendered
    assert TEST_JOB.command not in rendered


def test_from_database_ignores_other_schemas() -> None:
    assert PGCronJob.from_database(sess=None, schema="public") == []  # type: ignore[arg-type]


@pytest.fixture()
def pg_cron(engine) -> Generator[None, None, None]:
    """Skips the test if pg_cron isn't installed/preloaded on the test Postgres instance.

    Stock `postgres` docker images (used by this repo's default local/CI setup) don't ship pg_cron,
    and pg_cron additionally requires `shared_preload_libraries = 'pg_cron'` at server start, which
    a plain `CREATE EXTENSION` can't retrofit. Point `PYTEST_DB` at an instance with pg_cron already
    preloaded to exercise these tests for real.
    """
    with engine.begin() as connection:
        try:
            connection.execute(text("create extension if not exists pg_cron"))
        except (ProgrammingError, OperationalError) as exc:
            pytest.skip(f"pg_cron is not available on the test Postgres instance: {exc}")
    yield
    with engine.begin() as connection:
        connection.execute(text("drop extension if exists pg_cron cascade"))


def test_create_revision(engine, pg_cron) -> None:
    register_entities([TEST_JOB], entity_types=[PGCronJob])

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "create"},
    )

    migration_create_path = TEST_VERSIONS_ROOT / "1_create.py"
    migration_contents = migration_create_path.read_text()

    assert "op.create_entity" in migration_contents
    assert "op.drop_entity" in migration_contents
    assert "op.replace_entity" not in migration_contents
    assert "from alembic_utils_extended.pg_cron_job import PGCronJob" in migration_contents

    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    with engine.begin() as connection:
        row = connection.execute(text("select schedule, active from cron.job where jobname = 'nightly_cleanup'")).one()
        assert row.schedule == "0 0 * * *"
        assert row.active is True

    run_alembic_command(engine=engine, command="downgrade", command_kwargs={"revision": "base"})
    with engine.begin() as connection:
        count = connection.execute(text("select count(*) from cron.job where jobname = 'nightly_cleanup'")).scalar()
        assert count == 0


def test_update_revision(engine, pg_cron, execute_all) -> None:
    with engine.begin() as connection:
        execute_all(connection, TEST_JOB.to_sql_statement_create())

    updated_job = PGCronJob(
        signature=TEST_JOB.signature,
        schedule="30 2 * * *",
        command=TEST_JOB.command,
        database=TEST_JOB.database,
        username=TEST_JOB.username,
    )
    register_entities([updated_job], entity_types=[PGCronJob])

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "2", "message": "replace"},
    )

    migration_replace_path = TEST_VERSIONS_ROOT / "2_replace.py"
    migration_contents = migration_replace_path.read_text()

    assert "op.replace_entity" in migration_contents
    assert "op.create_entity" not in migration_contents
    assert "op.drop_entity" not in migration_contents

    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    with engine.begin() as connection:
        schedule = connection.execute(text("select schedule from cron.job where jobname = 'nightly_cleanup'")).scalar()
        assert schedule == "30 2 * * *"


def test_noop_revision(engine, pg_cron, execute_all) -> None:
    with engine.begin() as connection:
        execute_all(connection, TEST_JOB.to_sql_statement_create())

    register_entities([TEST_JOB], entity_types=[PGCronJob])
    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "3", "message": "do_nothing"},
    )
    migration_do_nothing_path = TEST_VERSIONS_ROOT / "3_do_nothing.py"
    migration_contents = migration_do_nothing_path.read_text()

    assert "op.create_entity" not in migration_contents
    assert "op.drop_entity" not in migration_contents
    assert "op.replace_entity" not in migration_contents


def test_drop_revision(engine, pg_cron, execute_all) -> None:
    register_entities([], entity_types=[PGCronJob])

    with engine.begin() as connection:
        execute_all(connection, TEST_JOB.to_sql_statement_create())

    run_alembic_command(
        engine=engine,
        command="revision",
        command_kwargs={"autogenerate": True, "rev_id": "1", "message": "drop"},
    )

    migration_create_path = TEST_VERSIONS_ROOT / "1_drop.py"
    migration_contents = migration_create_path.read_text()

    assert "op.drop_entity" in migration_contents
    assert "from alembic_utils_extended.pg_cron_job import PGCronJob" in migration_contents

    run_alembic_command(engine=engine, command="upgrade", command_kwargs={"revision": "head"})
    with engine.begin() as connection:
        count = connection.execute(text("select count(*) from cron.job where jobname = 'nightly_cleanup'")).scalar()
        assert count == 0


def test_anonymous_jobs_are_ignored(engine, pg_cron) -> None:
    with engine.begin() as connection:
        connection.execute(text("select cron.schedule('* * * * *', 'select 1')"))
        assert PGCronJob.from_database(sess=connection, schema="cron") == []
