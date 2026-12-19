"""Library retro & approval pipeline (``cauce retro`` / ``core.library.ingest``).

Gathers handoffs and lessons from finished tasks via ``core.store.Store``,
writes unapproved draft proposals into ``library/_proposed/``, and promotes
human-approved proposals into ``library/<kind>s/`` while regenerating
``library/index.yaml`` through B01's ``library/validate.py``.

Auto mode (``auto=True`` / ``--auto``) is strictly proposal-only.
"""

from .approval import approve_proposal, find_proposal, list_proposals, reject_proposal
from .cli import main
from .proposal import PROPOSAL_ONLY_FIELDS, run_retro
from .sources import EvidenceItem, RetroCorpus, TaskSnapshot, collect_retro_inputs
from .validator import KIND_DIRS, PROPOSED_DIRNAME

__all__ = [
    "KIND_DIRS",
    "PROPOSAL_ONLY_FIELDS",
    "PROPOSED_DIRNAME",
    "EvidenceItem",
    "RetroCorpus",
    "TaskSnapshot",
    "approve_proposal",
    "collect_retro_inputs",
    "find_proposal",
    "list_proposals",
    "main",
    "reject_proposal",
    "run_retro",
]
