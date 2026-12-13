package waferloop.eda_test

import data.waferloop.eda
import rego.v1

tools := {"rtl": ["lint"], "spec": []}

test_allows_listed_tool if {
	eda.allow with input as {"agent": "rtl", "pinned": "rtl", "tool": "lint"} with data.eda_tools as tools
}

test_denies_unlisted_tool if {
	not eda.allow with input as {"agent": "rtl", "pinned": "rtl", "tool": "place_route"} with data.eda_tools as tools
}

test_denies_agent_with_no_tools if {
	not eda.allow with input as {"agent": "spec", "pinned": "spec", "tool": "lint"} with data.eda_tools as tools
}

test_denies_identity_mismatch if {
	not eda.allow with input as {"agent": "rtl", "pinned": "spec", "tool": "lint"} with data.eda_tools as tools
}

test_denies_unknown_agent if {
	not eda.allow with input as {"agent": "root", "pinned": "root", "tool": "lint"} with data.eda_tools as tools
}

test_denies_when_input_missing if {
	not eda.allow with input as {} with data.eda_tools as tools
}
