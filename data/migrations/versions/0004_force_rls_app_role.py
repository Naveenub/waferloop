"""force RLS on every tenant table and create the non-owner application role

0001/0003 enabled RLS, but a table owner (and any member of the owner role) bypasses RLS unless FORCE is set, so an app that 
connected as the migration role saw every tenant. This revision:

  1. FORCE ROW LEVEL SECURITY on all tenant-scoped tables: even the owner is subject to the policies (only superusers and 
     BYPASSRLS roles are exempt, and the app guard rejects those).
  2. Creates `wl_app` (NOLOGIN, NOSUPERUSER, NOBYPASSRLS, not an owner) with DML on the RLS-protected tables only. The 
     deployment enables login and sets the password out of band (infra/k3s/migrate.sh); this file never carries a credential.

Tables with no RLS yet (design, flow_run, ... see 0001) are deliberately not granted to wl_app: give them policies first, 
then extend GRANTED.

Revision ID: 0004
"""

from alembic import op

revision = "0004"
down_revision = "0003"

APP_ROLE = "wl_app"
# Directly scoped (0001) then child tables (0003).
RLS_TABLES = [
    "project",
    "agent_run",
    "fab",
    "equipment",
    "process_step",
    "lot",
    "spc_chart",
    "excursion",
    "wafer",
    "track_event",
    "measurement",
    "wafer_map",
]
GRANTED = [*RLS_TABLES]


def upgrade_sql() -> list[str]:
    stmts = [
        f"do $$ begin if not exists (select 1 from pg_roles where rolname = '{APP_ROLE}') then "
        f"create role {APP_ROLE} nologin nosuperuser nocreatedb nocreaterole noinherit "
        f"nobypassrls; end if; end $$",
        # Only alter a role that is wrong: naming SUPERUSER at all needs a superuser, and the
        # owner that runs migrations on CloudNativePG is not one. A wrong role still fails loudly.
        f"do $$ begin if exists (select 1 from pg_roles where rolname = '{APP_ROLE}' "
        f"and (rolsuper or rolbypassrls)) then "
        f"alter role {APP_ROLE} nobypassrls nosuperuser; end if; end $$",
        f"grant usage on schema public to {APP_ROLE}",
        f"grant select on tenant to {APP_ROLE}",
    ]
    for t in RLS_TABLES:
        stmts.append(f"alter table {t} force row level security")
    for t in GRANTED:
        stmts.append(f"grant select, insert, update, delete on {t} to {APP_ROLE}")
    stmts.append(f"grant usage on all sequences in schema public to {APP_ROLE}")
    return stmts


def upgrade() -> None:
    for s in upgrade_sql():
        op.execute(s)


def downgrade() -> None:
    for t in reversed(GRANTED):
        op.execute(f"revoke all on {t} from {APP_ROLE}")
    op.execute(f"revoke all on tenant from {APP_ROLE}")
    op.execute(f"revoke all on all sequences in schema public from {APP_ROLE}")
    op.execute(f"revoke usage on schema public from {APP_ROLE}")
    for t in reversed(RLS_TABLES):
        op.execute(f"alter table {t} no force row level security")
    # The role itself is kept: dropping a role that may own sessions or default ACLs is a deliberate operator action.
