"""Upkeep that runs on its own: disputes nothing else settled are settled by time, and waiting changes that waited
past apply_after apply. A person can settle a dispute sooner."""

import logging
from datetime import datetime

from knowr import process, edits, approvals, changes, review
from knowr.edits import EditError
from knowr.index import Index, local_time
from knowr.instance import Space
from knowr.approvals import ClaimInfo
from knowr.pages import parse_page
from knowr.resolve import side_of, weigh
from knowr.review import ReviewError

log = logging.getLogger("knowr.settle")

# Each current claim, with the members' tokens ('' for none), the places its sources came from, and when each was last
# modified, or else received, leaving out sources of what a claim keeps from the one it replaced.
DISPUTED = """
SELECT v.claim_id, v.page, v.disputes, v.recorded_from,
    list(DISTINCT coalesce(r.token, '')) FILTER (WHERE s.raw_path IS NOT NULL),
    list(DISTINCT coalesce(r.origin_path, s.raw_path)) FILTER (WHERE s.raw_path IS NOT NULL),
    list(DISTINCT coalesce(r.origin_modified_at, r.received_at)) FILTER (WHERE s.raw_path IS NOT NULL)
FROM fact_claim_version v
LEFT JOIN claim_source s ON s.claim_id = v.claim_id AND NOT s.kept
LEFT JOIN raw_source r ON r.path = s.raw_path
WHERE v.status = 'current' AND v.recorded_to IS NULL
GROUP BY ALL
"""


def settle_disputes(space: Space, index: Index, now: datetime | None = None) -> list[dict]:
    """Settles each dispute that has lasted longer than disputes.settle_after: the side with more support wins, or on
    a tie the claim whose newest source is newer, or else the one recorded later, and the other is removed, in one
    commit on main. A dispute with a claim that's gone ends at once, with nothing removed."""
    setting = (space.approvals.get("disputes") or {}).get("settle_after", "1d")
    wait = approvals.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    with index.reading() as snapshot:
        rows = snapshot.con.execute(DISPUTED).fetchall()
    current = {row[0]: (row[1], local_time(row[3])) for row in rows}
    sides = {row[0]: side_of(ClaimInfo("", None, "", tokens=frozenset(row[4] or ()), origins=frozenset(row[5] or ()))) for row in rows}
    table = space.members
    dated = {row[0]: approvals.newest(row[6] or ()) for row in rows}
    late = {row[0] for row in rows if (now - local_time(row[3])).total_seconds() >= wait}
    due = [(row[0], row[1], list(row[2])) for row in rows if row[2] and (row[0] in late or any(other not in current for other in row[2]))]
    if not due:
        return []
    repo = space.repo
    settled: list[dict] = []
    with repo.write_lock():
        main = repo.resolve(changes.MAIN)
        assert main is not None
        texts: dict[str, str] = {}
        removes: dict[str, str] = {}
        ended: list[str] = []

        def text(path: str) -> str:
            if path not in texts:
                texts[path] = repo.show(main, path).decode("utf-8")
            return texts[path]

        for claim_id, page, disputes in due:
            if claim_id in removes:
                continue
            try:
                if gone := [other for other in disputes if other not in current]:
                    ended.append(f"{claim_id} no longer disputes {', '.join(gone)}, which {'is' if len(gone) == 1 else 'are'} gone")
                if claim_id not in late:
                    texts[page] = edits.set_disputes(text(page), page, claim_id, [other for other in disputes if other in current])
                    continue
                for other in disputes:
                    if other in removes or other not in current:
                        continue
                    mine, theirs = weigh([sides[claim_id], sides[other]], table)
                    ours, others = dated[claim_id], dated[other]
                    by_source = ours is not None and others is not None and ours != others
                    newer = ours > others if by_source else current[claim_id][1] >= current[other][1]  # type: ignore[operator]
                    winner, loser = (claim_id, other) if mine > theirs or (mine == theirs and newer) else (other, claim_id)
                    why = "the claim with more support stays" if mine != theirs else "the claim with the newer source stays" if by_source else "the newer claim stays"
                    where = current[loser][0]
                    texts[where] = edits.remove_claim(text(where), where, loser)
                    removes[loser] = f"lost a dispute with {winner}: nothing settled it within {setting}, so {why}"
                    settled.append({"winner": winner, "loser": loser})
                    if loser == claim_id:
                        break
                if claim_id not in removes:
                    texts[page] = edits.set_disputes(text(page), page, claim_id, [])
            except EditError as error:
                log.warning("settle: space %s: can't settle the dispute of claim %s: %s", space.name, claim_id, error)
        files = {path: value.encode("utf-8") for path, value in texts.items() if value != repo.show(main, path).decode("utf-8")}
        if not files:
            return settled
        lines = [f"{item['winner']} stays; {item['loser']} removed" for item in settled] + ended
        trailers = [f"Knowr-Remove: {claim_id}: {reason}" for claim_id, reason in removes.items()]
        message = "knowr: settle disputes\n\n" + ("\n".join(lines) + "\n\n" if lines else "") + "\n".join([*trailers, process.AUTO_DECISION]) + "\n"
        commit = repo.make_commit(main, files, message, now.replace(microsecond=0).isoformat())
        review._fast_forward(space, commit)
    log.info("settle: space %s: settled %d dispute(s) by time", space.name, len(settled))
    return settled



def decide(space: Space, index: Index, claim_id: str, keep: str, name: str, reason: str = "") -> dict:
    """Settles the dispute a claim marks, as a person chose, in one commit on main: keep names the claim that stays,
    and those it was in dispute with are removed, or it's "both", which keeps every claim and ends the dispute."""
    reason = review._one_line(reason)
    if len(reason) > review.REASON_LIMIT:
        raise ReviewError(400, f"the reason is {len(reason)} characters; the most is {review.REASON_LIMIT}")
    with index.reading() as snapshot:
        pages = {row[0]: row[1] for row in snapshot.con.execute(DISPUTED).fetchall()}
    repo = space.repo
    with repo.write_lock():
        main = repo.resolve(changes.MAIN)
        assert main is not None
        texts = {path: repo.show(main, path).decode("utf-8") for path in set(pages.values()) if repo.tree(main, [path])}
        marked = [claim for claim in parse_page(texts.get(pages.get(claim_id, ""), ""), pages.get(claim_id, "")).claims if claim.id == claim_id]
        rivals = [rival for claim in marked if claim.footnote for rival in claim.footnote.disputes]
        if not rivals:
            raise ReviewError(409, f"claim {claim_id} isn't disputing another claim now")
        if keep not in ("both", claim_id, *rivals):
            raise ReviewError(400, f"keep must be both or a claim in the dispute: {', '.join([claim_id, *rivals])}")
        losers = [] if keep == "both" else rivals if keep == claim_id else [claim_id]
        losers = [loser for loser in losers if pages.get(loser) in texts]
        why = f"settled by {review._one_line(name)}" + (f": {reason}" if reason else "")
        changed = dict(texts)
        try:
            for loser in losers:
                changed[pages[loser]] = edits.remove_claim(changed[pages[loser]], pages[loser], loser)
            if claim_id not in losers:
                changed[pages[claim_id]] = edits.set_disputes(changed[pages[claim_id]], pages[claim_id], claim_id, [])
        except EditError as error:
            raise ReviewError(409, str(error)) from None
        body = f"{keep} stays; {', '.join(losers)} removed" if losers else f"{', '.join([claim_id, *rivals])} stay"
        trailers = [f"Knowr-Remove: {loser}: lost a dispute with {keep}, {why}" for loser in losers]
        message = f"knowr: settle a dispute\n\n{body}\n\n" + "\n".join([*trailers, f"Knowr-Decision: {why}"]) + "\n"
        files = {path: text.encode("utf-8") for path, text in changed.items() if text != texts[path]}
        commit = repo.make_commit(main, files, message, datetime.now().astimezone().replace(microsecond=0).isoformat())
        review._fast_forward(space, commit)
    return {"claim": claim_id, "kept": keep, "removed": losers, "commit": commit}


def upkeep(space: Space, index: Index, now: datetime | None = None) -> dict:
    """One round of upkeep for a space: disputes settled by time, then waiting changes past apply_after."""
    settled = settle_disputes(space, index, now)
    expired = process.expire(space, now)
    return {"settled": settled, "expired": expired}
