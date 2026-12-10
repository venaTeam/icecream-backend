"""What the turn loop needs to know about a tool: its labels and the shape of its outcome."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

TOOL_LABELS = {
    "check_rule": "Checked compliance",
    "get_rule_definition": "Read rule definition",
    "review_folder": "Scanned folder",
    "list_operators": "Listed operators",
    "suggest_changes": "Prepared suggestions",
    "validate_draft": "Checked the draft",
    "list_known_values": "Looked up existing values",
    "gather_evidence": "Read the rule's evidence",
    "propose_migration": "Prepared the V2 rule",
    "dry_run": "Ran a dry run",
    "team_progress": "Read the team's progress",  # TX-47
    # Pending Yarin's approval: new texts.
    "list_team_rules": "Listed the team's rules",
    "rule_alerts": "Read the rule's alerts",
}


@dataclass(frozen=True)
class ToolOutcome:
    content: dict[str, Any]
    ok: bool
    label: str
