"""Upkeep that runs on its own: disputes nothing else settled are settled by time, and held proposals that waited
past hold_expires merge."""

import logging
from datetime import datetime

from knowr import digest, edits, policy, proposals, review
from knowr.edits import EditError
from knowr.index import Index, local_time
from knowr.instance import Space
from knowr.policy import ClaimInfo
from knowr.resolve import side_of, weigh

log = logging.getLogger("knowr.settle")

# Each current claim, with the members' tokens ('' for none) and the places its sources came from.
DISPUTED = """
SELECT v.claim_id, v.page, v.disputes, v.recorded_from,
    list(DISTINCT coalesce(r.token, '')) FILTER (WHERE s.raw_path IS NOT NULL),
    list(DISTINCT coalesce(r.origin_path, s.raw_path)) FILTER (WHERE s.raw_path IS NOT NULL)
FROM fact_claim_version v
LEFT JOIN claim_source s ON s.claim_id = v.claim_id
LEFT JOIN raw_input r ON r.path = s.raw_path
WHERE v.status = 'current' AND v.recorded_to IS NULL
GROUP BY ALL
"""


def settle_disputes(space: Space, index: Index, now: datetime | None = None) -> list[dict]:
    """Settles each dispute that has lasted longer than disputes.settle_after: the side with more support wins, or on
    a tie the claim recorded later, and the other is retracted, in one commit on main. A dispute with a claim that's
    gone ends with nothing retracted."""
    setting = (space.policy.get("disputes") or {}).get("settle_after", "1d")
    wait = policy.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    with index.reading() as snapshot:
        rows = snapshot.con.execute(DISPUTED).fetchall()
    current = {row[0]: (row[1], local_time(row[3])) for row in rows}
    sides = {row[0]: side_of(ClaimInfo("", None, "", tokens=frozenset(row[4] or ()), origins=frozenset(row[5] or ()))) for row in rows}
    table = space.members
    due = [(row[0], row[1], list(row[2])) for row in rows if row[2] and (now - local_time(row[3])).total_seconds() >= wait]
    if not due:
        return []
    repo = space.repo
    settled: list[dict] = []
    with repo.write_lock():
        main = repo.resolve(proposals.MAIN)
        assert main is not None
        texts: dict[str, str] = {}
        retracts: dict[str, str] = {}

        def text(path: str) -> str:
            if path not in texts:
                texts[path] = repo.show(main, path).decode("utf-8")
            return texts[path]

        for claim_id, page, disputes in due:
            if claim_id in retracts:
                continue
            try:
                for other in disputes:
                    if other in retracts or other not in current:
                        continue
                    mine, theirs = weigh([sides[claim_id], sides[other]], table)
                    newer = current[claim_id][1] >= current[other][1]
                    winner, loser = (claim_id, other) if mine > theirs or (mine == theirs and newer) else (other, claim_id)
                    why = "the newer claim stays" if mine == theirs else "the claim with more support stays"
                    where = current[loser][0]
                    texts[where] = edits.retract_claim(text(where), where, loser)
                    retracts[loser] = f"lost a dispute with {winner}: nothing settled it within {setting}, so {why}"
                    settled.append({"winner": winner, "loser": loser})
                    if loser == claim_id:
                        break
                if claim_id not in retracts:
                    texts[page] = edits.set_disputes(text(page), page, claim_id, [])
            except EditError as error:
                log.warning("settle: space %s: can't settle the dispute of claim %s: %s", space.name, claim_id, error)
        files = {path: value.encode("utf-8") for path, value in texts.items() if value != repo.show(main, path).decode("utf-8")}
        if not files:
            return settled
        lines = [f"{item['winner']} stays; {item['loser']} retracted" for item in settled]
        trailers = [f"Knowr-Retract: {claim_id}: {reason}" for claim_id, reason in retracts.items()]
        message = "knowr: settle disputes\n\n" + ("\n".join(lines) + "\n\n" if lines else "") + "\n".join([*trailers, digest.AUTO_DECISION]) + "\n"
        commit = repo.make_commit(main, files, message, now.replace(microsecond=0).isoformat())
        review._fast_forward(space, commit)
    log.info("settle: space %s: settled %d dispute(s) by time", space.name, len(settled))
    return settled


def upkeep(space: Space, index: Index, now: datetime | None = None) -> dict:
    """One round of upkeep for a space: disputes settled by time, then held proposals past hold_expires."""
    settled = settle_disputes(space, index, now)
    expired = digest.expire(space, now)
    return {"settled": settled, "expired": expired}
