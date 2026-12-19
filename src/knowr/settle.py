"""Upkeep that runs on its own: disputes nothing else settled are settled by time, and held proposals that waited
past hold_expires merge."""

import logging
from datetime import datetime

from knowr import digest, edits, policy, proposals, review
from knowr.edits import EditError
from knowr.index import Index, local_time
from knowr.instance import Space

log = logging.getLogger("knowr.settle")

DISPUTED = """
SELECT claim_id, page, disputes, recorded_from FROM fact_claim_version
WHERE status = 'current' AND recorded_to IS NULL
"""


def settle_disputes(space: Space, index: Index, now: datetime | None = None) -> list[dict]:
    """Settles each dispute that has lasted longer than disputes.settle_after: the claim recorded later wins and the
    other is retracted, in one commit on main. A dispute with a claim that's gone ends with nothing retracted."""
    setting = (space.policy.get("disputes") or {}).get("settle_after", "1d")
    wait = policy.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    with index.reading() as snapshot:
        rows = snapshot.con.execute(DISPUTED).fetchall()
    current = {claim_id: (page, local_time(recorded)) for claim_id, page, _, recorded in rows}
    due = [(claim_id, page, list(disputes)) for claim_id, page, disputes, recorded in rows if disputes and (now - local_time(recorded)).total_seconds() >= wait]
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
                    winner, loser = (claim_id, other) if current[claim_id][1] >= current[other][1] else (other, claim_id)
                    where = current[loser][0]
                    texts[where] = edits.retract_claim(text(where), where, loser)
                    retracts[loser] = f"lost a dispute with {winner}: nothing settled it within {setting}, so the newer claim stays"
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
