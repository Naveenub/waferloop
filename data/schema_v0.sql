create table tenant(id uuid primary key, name text unique not null, created_at timestamptz default now());
create table project(id uuid primary key, tenant_id uuid references tenant, name text, pdk text not null, created_at timestamptz default now(), unique(tenant_id,name));
create table design(id uuid primary key, project_id uuid references project, name text, top_module text, spec_uri text);
create table design_version(id uuid primary key, design_id uuid references design, git_sha text, rtl_uri text, parent_id uuid references design_version, created_by text, created_at timestamptz default now());

create table flow_run(id uuid primary key, design_version_id uuid references design_version, flow text, config jsonb, config_hash text, tool_versions jsonb, status text, started_at timestamptz, finished_at timestamptz);
create table stage_run(id uuid primary key, flow_run_id uuid references flow_run, stage text, status text, log_uri text, started_at timestamptz, finished_at timestamptz);
create table artifact(id uuid primary key, stage_run_id uuid references stage_run, kind text, uri text, sha256 text, bytes bigint);
create table ppa_metric(flow_run_id uuid references flow_run, wns_ns real, tns_ns real, area_um2 real, power_mw real, utilization real, drc_count int, lvs_clean boolean, primary key(flow_run_id));
create table violation(id bigserial primary key, stage_run_id uuid references stage_run, kind text, rule text, severity text, bbox jsonb, message text);

create table agent_run(id uuid primary key, tenant_id uuid references tenant, workflow_id text, goal text, model text, status text, cost_usd numeric, started_at timestamptz, finished_at timestamptz);
create table agent_step(id bigserial primary key, agent_run_id uuid references agent_run, seq int, role text, kind text, content jsonb, tokens_in int, tokens_out int, created_at timestamptz default now());
create table tool_call(id uuid primary key, agent_step_id bigint references agent_step, tool text, args jsonb, result_ref text, exit_code int, duration_ms int);
create table approval(id uuid primary key, agent_run_id uuid references agent_run, action text, requested_by text, decided_by text, decision text, reason text, decided_at timestamptz);
create table eval_run(id uuid primary key, suite text, model text, git_sha text, results jsonb, created_at timestamptz default now());

create table fab(id uuid primary key, tenant_id uuid references tenant, name text);
create table equipment(id uuid primary key, fab_id uuid references fab, name text, type text, chamber_count int, protocol text);
create table process_step(id uuid primary key, fab_id uuid references fab, route text, seq int, name text, equipment_type text, recipe_id text);
create table lot(id uuid primary key, fab_id uuid references fab, product text, started_at timestamptz, priority int, status text);
create table wafer(id uuid primary key, lot_id uuid references lot, slot int, status text);
create table track_event(id bigserial primary key, wafer_id uuid references wafer, step_id uuid references process_step, equipment_id uuid references equipment, recipe_id text, ts_in timestamptz, ts_out timestamptz);
create table measurement(id bigserial primary key, wafer_id uuid references wafer, step_id uuid references process_step, param text, site int, value double precision, unit text, ts timestamptz);
create table spc_chart(id uuid primary key, fab_id uuid references fab, param text, step_id uuid references process_step, ucl real, lcl real, cl real, rules jsonb);
create table excursion(id uuid primary key, fab_id uuid references fab, detected_at timestamptz, chart_id uuid references spc_chart, status text, root_cause jsonb, confirmed_by text);
create table wafer_map(id uuid primary key, wafer_id uuid references wafer, step_id uuid references process_step, uri text, label text, label_source text);
