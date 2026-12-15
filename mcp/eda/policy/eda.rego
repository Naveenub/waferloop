# EDA MCP and agent-graph tool policy (blueprint section 12). Default deny.
# The tool lists live in data.json (generated from agents.policy.ALLOWED_TOOLS; a test keeps them in sync). Per-run call 
# caps stay in agents.policy: OPA is stateless and sees one call at a time.
package waferloop.eda

import rego.v1

default allow := false

# Agents with an empty list (spec, planner, reviewer) get no tools. For the MCP server `pinned` is the process identity; 
# for in-process graphs the graph passes the agent name it is running as.
allow if {
	input.agent == input.pinned
	input.tool in data.eda_tools[input.agent]
}
