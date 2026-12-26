"""Provide the decision module."""

from datetime import datetime
from enum import Enum, StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ThreatClass(StrEnum):
    """Represent ThreatClass."""

    PHISHING = "phishing"
    IMPERSONATION = "impersonation"
    CREDENTIAL_THEFT = "credential_theft"
    PAYMENT_FRAUD = "payment_fraud"
    MALWARE = "malware"
    SOCIAL_MANIPULATION = "social_manipulation"


class Contradiction(BaseModel):
    """Represent Contradiction."""

    claim_a: str
    claim_b: str
    critical: bool
    kind: Literal["direct_negation", "source_disagreement", "stale_vs_fresh"]


class RiskLevel(int, Enum):
    """Represent RiskLevel."""

    NONE = 0
    WEAK = 1
    SUSPECTED = 2
    CONFIRMED = 3


class Verdict(BaseModel):
    """Represent Verdict."""

    threat_class: ThreatClass
    level: RiskLevel
    supporting_claim_ids: list[str]
    refuting_claim_ids: list[str] = Field(default_factory=list)
    rule_id: str


class DecisionStatus(StrEnum):
    """Represent DecisionStatus."""

    DECIDED = "decided"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    ANALYSIS_UNAVAILABLE = "analysis_unavailable"


class DecisionRecord(BaseModel):
    """Represent DecisionRecord."""

    decision_id: UUID
    investigation_id: UUID
    status: DecisionStatus
    verdicts: list[Verdict]
    resolved_hypotheses_ids: list[str]
    unresolved_hypotheses_ids: list[str]
    contradictions: list[Contradiction]
    decided_at: datetime
