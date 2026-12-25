"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from src.db.models.agents import (
    A2AMessageRow,
    AgentEvent,
    AgentRecord,
    AgentRun,
    Conversation,
    McpToolCall,
    Message,
    Notification,
    NotificationRead,
    WorkflowRun,
)
from src.db.models.governance import EvaluationRun, LlmUsage, ModelHistory, ModelRecord
from src.db.models.knowledge import (
    Document,
    DocumentChunk,
    DocumentVersion,
    IngestionJob,
    KbState,
    SeedState,
)
from src.db.models.ml import FraudPrediction, MlPrediction, RiskScore
from src.db.models.payments import Account, Customer, Transaction
from src.db.models.portfolio import (
    Approval,
    ApprovalEvent,
    Holding,
    Order,
    Portfolio,
    RiskLimit,
    Trade,
)
from src.db.models.reference import Benchmark, FinancialStatement, Instrument, MarketData
from src.db.models.security import AuditLog, Permission, RolePermission, RoleRow, User
from src.db.models.tenancy import AppUser, Tenant, TenantMembership, TenantSettings

__all__ = [
    "A2AMessageRow",
    "Account",
    "AgentEvent",
    "AgentRecord",
    "AgentRun",
    "AppUser",
    "Approval",
    "ApprovalEvent",
    "AuditLog",
    "Benchmark",
    "Conversation",
    "Customer",
    "Document",
    "DocumentChunk",
    "DocumentVersion",
    "EvaluationRun",
    "FinancialStatement",
    "FraudPrediction",
    "Holding",
    "IngestionJob",
    "Instrument",
    "KbState",
    "LlmUsage",
    "MarketData",
    "McpToolCall",
    "Message",
    "MlPrediction",
    "ModelHistory",
    "ModelRecord",
    "Notification",
    "NotificationRead",
    "Order",
    "Permission",
    "Portfolio",
    "RiskLimit",
    "RiskScore",
    "RolePermission",
    "RoleRow",
    "SeedState",
    "Tenant",
    "TenantMembership",
    "TenantSettings",
    "Trade",
    "Transaction",
    "User",
    "WorkflowRun",
]
