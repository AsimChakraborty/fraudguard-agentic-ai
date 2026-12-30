"""Approved tools exposed to the investigation agent (FR-05)."""

from agents.tools.base import (
    Tool,
    ToolError,
    ToolExecutionError,
    ToolInputError,
    ToolNotFoundError,
    ToolPermissionError,
    ToolTimeoutError,
    execute_tool,
)
from agents.tools.context import ToolContext
from agents.tools.policies import (
    NullPolicyRetriever,
    PolicyPassage,
    PolicyRetriever,
    SearchFraudPoliciesTool,
    policy_evidence_ref,
)
from agents.tools.reports import (
    CreateInvestigationReportInput,
    CreateInvestigationReportTool,
)
from agents.tools.transactions import (
    CompareTransactionBehaviorInput,
    CompareTransactionBehaviorTool,
    GetCustomerAggregatesInput,
    GetCustomerAggregatesTool,
    GetCustomerHistoryInput,
    GetCustomerHistoryTool,
    GetTransactionInput,
    GetTransactionTool,
    transaction_to_dict,
)

__all__ = [
    "CompareTransactionBehaviorInput",
    "CompareTransactionBehaviorTool",
    "CreateInvestigationReportInput",
    "CreateInvestigationReportTool",
    "GetCustomerAggregatesInput",
    "GetCustomerAggregatesTool",
    "GetCustomerHistoryInput",
    "GetCustomerHistoryTool",
    "GetTransactionInput",
    "GetTransactionTool",
    "NullPolicyRetriever",
    "PolicyPassage",
    "PolicyRetriever",
    "SearchFraudPoliciesTool",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolExecutionError",
    "ToolInputError",
    "ToolNotFoundError",
    "ToolPermissionError",
    "ToolTimeoutError",
    "execute_tool",
    "policy_evidence_ref",
    "transaction_to_dict",
]
