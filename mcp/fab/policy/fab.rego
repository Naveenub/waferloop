# Fab MCP tool policy (blueprint section 12). Default deny.
# The tool lists live in data.json (generated from mcp_fab.policy.POLICY; a test keeps them in sync).
package waferloop.fab

import rego.v1

default allow := false

# The caller's identity is pinned per server process; the request body's claim must match it.
allow if {
	input.agent == input.pinned
	input.tool in data.fab_tools[input.agent]
}
