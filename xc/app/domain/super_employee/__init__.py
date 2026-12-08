"""Message kinds and task states shared by super-employee dispatch and recovery."""

DISPATCHER_MESSAGE_KIND = "dispatcher"
PARA_TERMINAL_TASK_STATUSES = {"completed", "failed", "merged", "merge_conflict", "cancelled"}
