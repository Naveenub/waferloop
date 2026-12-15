export type AuthConfig = {
  client_id: string;
  authorization_endpoint: string;
  token_endpoint: string;
  end_session_endpoint: string;
};
export type Me = { sub: string; tenant_id: string; roles: string[] };
export type ChecklistItem = { done: boolean; text: string };
export type Checklist = { phase: string; title: string; done: number; open: number; items: ChecklistItem[] };
export type Pdk = { key: string; librelane_name: string };
export type DesignRun = { run_id: string; status: string; result: Record<string, unknown> | null };
export type Artifact = { path: string; size: number };
export type Approval = { gate: string; decision: string; decided_by: string; decided_at: string; reason: string | null };
export type Viewers = { layout: boolean; waveform: boolean };
export type LayoutInfo = {
  top_cell: string;
  dbu: number;
  bbox: [number, number, number, number];
  layers: { layer: number; datatype: number; name: string }[];
};
