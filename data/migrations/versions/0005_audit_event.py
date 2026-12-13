"""audit_event: the Postgres copy of the hash-chained audit log

`data/audit_ship.py` copies records from the writers' JSONL file into this table. It is append-only by trigger (no UPDATE, 
DELETE or TRUNCATE) and the chain is re-checked on every insert: `seq` must be the previous `seq` + 1 and `prev` the 
previous `hash`, so a gap, a fork or a replayed record is refused by the database itself. `raw` keeps the exact JSONL line, 
so the chain can be re-verified from the table with `audit_log.verify_lines`.

The only role with access is `wl_audit` (INSERT and SELECT, NOLOGIN here; infra/k3s/migrate.sh enables login and sets the 
password out of band). Nobody else is granted anything, `wl_app` included. This is not tamper-proof against the table owner 
(who can drop a trigger): the object-lock bucket and its anchors are the copy that is. Tenant rows are not RLS-protected yet;
reading the log per tenant is an API concern (P7), not something this role does.

Revision ID: 0005
"""

from alembic import op

revision = "0005"
down_revision = "0004"

AUDIT_ROLE = "wl_audit"

# No `%` and no `:name` in these strings: alembic passes them through SQLAlchemy text().
GUARD_FN = """create function audit_event_guard() returns trigger language plpgsql as $$
declare last_seq bigint; last_hash text;
begin
  if tg_op <> 'INSERT' then
    raise exception 'audit_event is append-only';
  end if;
  perform pg_advisory_xact_lock(hashtext('audit_event'));
  select seq, hash into last_seq, last_hash from audit_event order by seq desc limit 1;
  if new.seq <> coalesce(last_seq, 0) + 1
     or new.prev <> coalesce(last_hash, repeat('0', 64)) then
    raise exception 'audit_event chain break';
  end if;
  return new;
end $$"""


def upgrade_sql() -> list[str]:
    return [
        "create table audit_event ("
        " seq bigint primary key check (seq > 0),"
        " tenant_id text,"
        " ts timestamptz not null,"
        " actor text not null,"
        " action text not null,"
        " resource text not null,"
        " outcome text not null,"
        " prev text not null check (length(prev) = 64),"
        " hash text not null unique check (length(hash) = 64),"
        " raw text not null)",
        "create index audit_event_tenant_ts on audit_event (tenant_id, ts)",
        "create index audit_event_action_ts on audit_event (action, ts)",
        GUARD_FN,
        "create trigger audit_event_insert before insert on audit_event"
        " for each row execute function audit_event_guard()",
        "create trigger audit_event_no_change before update or delete on audit_event"
        " for each row execute function audit_event_guard()",
        "create trigger audit_event_no_truncate before truncate on audit_event"
        " for each statement execute function audit_event_guard()",
        f"do $$ begin if not exists (select 1 from pg_roles where rolname = '{AUDIT_ROLE}') then "
        f"create role {AUDIT_ROLE} nologin nosuperuser nocreatedb nocreaterole noinherit "
        f"nobypassrls; end if; end $$",
        "revoke all on audit_event from public",
        f"grant usage on schema public to {AUDIT_ROLE}",
        f"grant select, insert on audit_event to {AUDIT_ROLE}",
    ]


def upgrade() -> None:
    for s in upgrade_sql():
        op.execute(s)


def downgrade() -> None:
    raise RuntimeError(
        "refusing to drop the audit trail: if it really must go, drop audit_event by hand"
    )
