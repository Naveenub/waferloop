package waferloop.fab_test

import data.waferloop.fab
import rego.v1

tools := {"fab_analyst": ["spc_evaluate", "rank_root_causes"], "sop_copilot": ["sop_search"]}

test_allows_listed_tool if {
	fab.allow with input as {"agent": "sop_copilot", "pinned": "sop_copilot", "tool": "sop_search"}
		with data.fab_tools as tools
}

test_denies_unlisted_tool if {
	not fab.allow with input as {"agent": "sop_copilot", "pinned": "sop_copilot", "tool": "spc_evaluate"}
		with data.fab_tools as tools
}

test_denies_identity_mismatch if {
	not fab.allow with input as {"agent": "fab_analyst", "pinned": "sop_copilot", "tool": "spc_evaluate"}
		with data.fab_tools as tools
}

test_denies_unknown_agent if {
	not fab.allow with input as {"agent": "root", "pinned": "root", "tool": "sop_search"}
		with data.fab_tools as tools
}

test_denies_when_input_missing if {
	not fab.allow with input as {} with data.fab_tools as tools
}
