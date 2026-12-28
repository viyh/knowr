"""What knowr knows of each current claim, from the index, for the approval rules, checks, and disputes."""

from collections.abc import Mapping

from knowr import approvals
from knowr.approvals import ClaimInfo
from knowr.index import local_time
from knowr.users import Senders

# Each current claim: its strength, since when it holds, when it was recorded, the day of its newest source (when that was
# last modified, or else when knowr received it), the files its sources are versions of, where each source came from (its
# file, or else the source), what says who sent them ('' for nothing), when each was last modified, or else received, and
# the projects whose own files they are. Sources of what a claim keeps from the one it replaced don't count as its own,
# but still show whether a person wrote it: the next two have the dates of those a person wrote, and whether one isn't a
# project's own file.
CLAIM_INFO = """
SELECT v.claim_id, v.strength, v.valid_from, v.recorded_from,
    max(coalesce(left(r.origin_modified_at, 10), left(r.received_at, 10))) FILTER (WHERE NOT s.kept),
    list(DISTINCT coalesce(r.origin_device || ':', '') || r.origin_path) FILTER (WHERE r.origin_path IS NOT NULL AND NOT s.kept),
    list(DISTINCT coalesce(r.origin_path, s.raw_path)) FILTER (WHERE NOT s.kept),
    list(DISTINCT coalesce(r.sender, '')) FILTER (WHERE NOT s.kept),
    list(DISTINCT coalesce(r.origin_modified_at, r.received_at)) FILTER (WHERE NOT s.kept),
    list(DISTINCT coalesce(r.origin_project, '')) FILTER (WHERE r.origin_preset = 'projects' AND NOT s.kept),
    list(DISTINCT coalesce(r.origin_modified_at, r.received_at)) FILTER (WHERE r.trust = 'user' OR list_contains(?, r.origin_label)),
    coalesce(bool_or((r.trust = 'user' OR list_contains(?, r.origin_label)) AND r.origin_preset IS DISTINCT FROM 'projects'), false), v.edited, v.claim_id IN (SELECT claim_id FROM can_rule)
FROM current_claim v
LEFT JOIN claim_source s ON s.claim_id = v.claim_id
LEFT JOIN raw_source r ON r.path = s.raw_path
GROUP BY ALL
"""


def claim_info(con, rules: Mapping, senders: Senders) -> dict[str, ClaimInfo]:
    """What the approval rules, and settling what claims contradict, need to know about each current claim. One that a
    person wrote on its page is theirs, whatever it cites."""
    labels = approvals.user_files(rules)
    return {
        claim_id: ClaimInfo(
            strength, valid_from, local_time(recorded).date().isoformat(), sourced, frozenset(files or ()), frozenset(origins or ()), frozenset(projects or ()),
            frozenset(map(senders.who, sent_by or ())), approvals.newest([*(wrote or []), local_time(edited).isoformat()] if edited else wrote or dates or ()), bool(wrote or edited), general, can_rule,
        )  # fmt: skip
        for claim_id, strength, valid_from, recorded, sourced, files, origins, sent_by, dates, projects, wrote, general, edited, can_rule in con.execute(CLAIM_INFO, [labels, labels]).fetchall()
    }
