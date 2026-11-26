create table sensor_trace(
  equipment_id UUID, chamber String, param String, ts DateTime64(3), value Float64, tenant_id UUID
) engine = MergeTree partition by toYYYYMM(ts) order by (equipment_id, param, ts);
