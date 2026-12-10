"""The runtime, model gateway and MCP adapter expose the same controlled tools."""

XIAOX_TOOL_NAMES = (
    "assess_task",
    "capability_search",
    "capability_describe",
    "execute_action",
    "execute_read",
    "execute_employee",
    "execute_excel_read",
    "execute_excel_structure",
    "execute_market_overview",
    "execute_delivery_overview",
    "task_evidence",
    "task_plan_read",
    "task_plan_revise",
    "task_recovery_context",
    "evaluate_task_plans",
    "propose_task_strategies",
    "revise_task_plan",
    "request_input",
)

# These two registered, parameterless, low-risk read actions use a host-owned
# contract digest. All other action envelopes retain their explicit digest.
HOST_CONTRACT_READ_TOOLS = {
    "execute_market_overview": ("market", "overview"),
    "execute_delivery_overview": ("delivery", "overview"),
}

DIRECT_ACTION_TOOLS = {
    **HOST_CONTRACT_READ_TOOLS,
    "execute_excel_read": ("excel_analysis", "read"),
    "execute_excel_structure": ("excel_analysis", "structure"),
}
