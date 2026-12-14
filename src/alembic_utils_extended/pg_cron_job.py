# pylint: disable=unused-argument,invalid-name,line-too-long


from typing import Generator

from sqlalchemy import text as sql_text
from sqlalchemy.sql.elements import TextClause

from alembic_utils_extended.replaceable_entity import ReplaceableEntity
from alembic_utils_extended.statement import (
    coerce_to_unquoted,
    normalize_whitespace,
)

CRON_SCHEMA = "cron"


class PGCronJob(ReplaceableEntity):
    """A pg_cron scheduled job compatible with `alembic revision --autogenerate`

    **Parameters:**

    * **signature** - *str*: The job's name (`cron.job.jobname`)
    * **schedule** - *str*: A pg_cron schedule expression (standard 5-field cron syntax, or pg_cron's
      `[1-59] seconds` syntax)
    * **command** - *str*: The SQL command pg_cron executes on schedule
    * **database** - *str*: The database `command` is executed against
    * **username** - *str*: The role `command` is executed as
    * **active** - *bool*: Whether the job is enabled. Defaults to True

    Jobs are scheduled with `cron.schedule_in_database`, which requires `database` and `username`
    explicitly rather than inferring them from whatever connection happens to apply the migration.

    pg_cron jobs are not schema-scoped in Postgres -- `cron.job` is a single, instance-wide table.
    Once any `PGCronJob` is registered with `register_entities`, this library treats every *named*
    row in `cron.job` as managed by code: any named job present in the database but not declared
    locally will be proposed for a `DropOp` on the next autogenerate. Do not hand-schedule jobs with
    `cron.schedule`/`cron.schedule_in_database` outside of a registered `PGCronJob` once adopted.
    Anonymous jobs (scheduled without a job name) have no stable identity and are ignored entirely.

    This also assumes alembic's connection is to the same database pg_cron's extension was created
    in (i.e. the database identified by the `cron.database_name` GUC) -- that's where `cron.job`
    lives, regardless of which `database` a given job's command executes against.
    """

    type_ = "cron_job"

    def __init__(
        self,
        signature: str,
        schedule: str,
        command: str,
        database: str,
        username: str,
        active: bool = True,
    ) -> None:
        self.schema: str = CRON_SCHEMA
        self.signature: str = coerce_to_unquoted(normalize_whitespace(signature))
        self.schedule: str = normalize_whitespace(schedule)
        self.command: str = command.strip()
        self.database: str = coerce_to_unquoted(normalize_whitespace(database))
        self.username: str = coerce_to_unquoted(normalize_whitespace(username))
        self.active: bool = active
        # Baked into one string purely so the base class's generic equality-by-definition
        # comparison (used for Create vs Replace vs NoOp detection) sees a change in any field.
        self.definition: str = (
            f"schedule={self.schedule!r} command={self.command!r} "
            f"database={self.database!r} username={self.username!r} active={self.active!r}"
        )

    def _schedule_statement(self) -> TextClause:
        return sql_text(
            "SELECT cron.schedule_in_database(:job_name, :schedule, :command, :database, :username, :active)"
        ).bindparams(
            job_name=self.signature,
            schedule=self.schedule,
            command=self.command,
            database=self.database,
            username=self.username,
            active=self.active,
        )

    def to_sql_statement_create(self) -> Generator[TextClause, None, None]:
        """Generates a SQL statement that schedules the job"""
        yield self._schedule_statement()

    def to_sql_statement_create_or_replace(self) -> Generator[TextClause, None, None]:
        """`cron.schedule_in_database` upserts by job name, so create-or-replace is identical to create"""
        yield self._schedule_statement()

    def to_sql_statement_drop(self, cascade=False) -> Generator[TextClause, None, None]:
        """Generates a SQL statement that unschedules the job"""
        yield sql_text("SELECT cron.unschedule(:job_name)").bindparams(job_name=self.signature)

    @property
    def identity(self) -> str:
        """A string that consistently and globally identifies a cron job.

        pg_cron enforces job name uniqueness per owning role, not per schema, so identity is the
        job name alone -- matching how `PGExtension.identity` ignores schema for the same reason.
        """
        return f"{self.__class__.__name__}: {self.signature}"

    def render_self_for_migration(self, omit_definition=False) -> str:
        """Render a string that is valid python code to reconstruct self in a migration"""
        var_name = self.to_variable_name()
        class_name = self.__class__.__name__
        schedule = "# not required for op" if omit_definition else self.schedule
        command = "# not required for op" if omit_definition else self.command

        return f"""{var_name} = {class_name}(
    signature={self.signature!r},
    schedule={schedule!r},
    command={command!r},
    database={self.database!r},
    username={self.username!r},
    active={self.active!r},
)\n"""

    @classmethod
    def from_database(cls, sess, schema=CRON_SCHEMA):
        """Get a list of all named pg_cron jobs defined in the database"""
        if schema not in (CRON_SCHEMA, "%"):
            return []

        sql = sql_text(
            """
            select
                jobname,
                schedule,
                command,
                database,
                username,
                active
            from
                cron.job
            where
                jobname is not null
            """
        )
        rows = sess.execute(sql).fetchall()
        return [
            cls(
                signature=jobname,
                schedule=schedule,
                command=command,
                database=database,
                username=username,
                active=active,
            )
            for jobname, schedule, command, database, username, active in rows
        ]
