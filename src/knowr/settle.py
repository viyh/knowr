"""Upkeep that runs on its own: disputes nothing else settled are settled by time, and waiting changes that waited
past apply_after apply. A person can settle a dispute sooner."""

import logging
from collections.abc import Mapping
from datetime import datetime

from knowr import approvals, changes, edits, review, waiting
from knowr.claims import claim_info
from knowr.edits import EditError
from knowr.index import Index, local_time
from knowr.instance import Space
from knowr.pages import claim_kind, page_kind, parse_page
from knowr.resolve import Side, alone, overruled, side_of, weigh
from knowr.review import ReviewError
from knowr.words import one_line

log = logging.getLogger("knowr.settle")

def settle_disputes(space: Space, index: Index, now: datetime | None = None, over: dict[str, str] | None = None) -> list[dict]:
    """Settles each dispute that has lasted longer than disputes.settle_after: a rule wins over a claim that can't be one,
    or else the side with more support wins, or on a tie the claim whose newest source is newer, or else the one recorded
    later, and the other is removed. Each is a change of its own on main. A dispute with a claim that's gone ends at
    once, with nothing removed, and its claim is added to over, with its page."""
    setting = (space.approvals.get("disputes") or {}).get("settle_after", "1d")
    wait = approvals.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT claim_id, page, disputes, recorded_from, section FROM current_claim").fetchall()
        facts = claim_info(snapshot.con, space.approvals, space.senders)
    current = {row[0]: (row[1], local_time(row[3])) for row in rows}
    pages = {row[0]: row[1] for row in rows}
    placed = {row[0] for row in rows if claim_kind(page_kind(row[1]), row[4]) == "policy"}
    sides = {claim_id: side_of(info) for claim_id, info in facts.items()}
    table = space.senders.priorities
    late = {row[0] for row in rows if (now - local_time(row[3])).total_seconds() >= wait or any(_outranks(sides, table, row[0], other) for other in row[2])}
    due = [(row[0], list(row[2])) for row in rows if row[2] and (row[0] in late or any(other not in current for other in row[2]))]
    settled: list[dict] = []
    if not due:
        return settled
    with space.repo.write_lock():
        removed: set[str] = set()
        ended: set[str] = set()
        for claim_id, disputes in due:
            rivals = [other for other in disputes if other in current and other not in removed]
            if claim_id in removed or claim_id not in late or not rivals:
                continue
            removes: dict[str, str] = {}
            for other in rivals:
                mine, theirs = weigh([sides[claim_id], sides[other]], table)
                ours, others = facts[claim_id].dated, facts[other].dated
                by_source = ours is not None and others is not None and ours != others
                newer = ours > others if by_source else current[claim_id][1] >= current[other][1]  # type: ignore[operator]
                winner, loser = (claim_id, other) if mine > theirs or (mine == theirs and newer) else (other, claim_id)
                rule = next((one for one, rival in ((claim_id, other), (other, claim_id)) if one in placed and overruled(facts, rival, one)), None)
                if rule:
                    winner, loser = (claim_id, other) if rule == claim_id else (other, claim_id)
                    removes[loser] = f"lost a dispute with {winner}, a rule, which it can't be"
                elif mine != theirs and alone((sides[claim_id], sides[other])):
                    removes[loser] = f"lost a dispute with {winner}, which you wrote"
                else:
                    why = "the claim with more support stays" if mine != theirs else "the claim with the newer source stays" if by_source else "the newer claim stays"
                    removes[loser] = f"lost a dispute with {winner}: nothing settled it within {setting}, so {why}"
                if loser == claim_id:
                    break
            try:
                settled.append(_settle(space, pages, claim_id, rivals, removes, changes.AUTO_DECISION, now))
            except EditError as error:
                log.warning("settle: space %s: can't settle the dispute of claim %s: %s", space.name, claim_id, error)
                continue
            removed |= removes.keys()
            ended.add(claim_id)
        ends = _end_disputes(space, pages, {claim_id: disputes for claim_id, disputes in due if claim_id not in ended | removed}, removed, now)
    if over is not None:
        over |= ends
    if settled:
        log.info("settle: space %s: settled %d dispute(s) by time", space.name, len(settled))
    return settled


def _outranks(sides: Mapping[str, Side], table: Mapping[str, int], claim_id: str, other: str) -> bool:
    """Whether a person wrote just one of two claims in a space with one user, which needs no wait."""
    if claim_id not in sides or other not in sides or not alone((sides[claim_id], sides[other])):
        return False
    mine, theirs = weigh([sides[claim_id], sides[other]], table)
    return mine != theirs


def _settle(space: Space, pages: dict[str, str], claim_id: str, rivals: list[str], removes: dict[str, str], decision: str, now: datetime) -> dict:
    """Settles the dispute a claim marks, as a change of its own on main: the claims in removes go, each for its
    reason, and the others stay. The caller holds the write lock."""
    repo = space.repo
    main = repo.resolve(changes.MAIN)
    assert main is not None
    kept = [side for side in (claim_id, *rivals) if side not in removes]
    before = {page: repo.show(main, page).decode("utf-8") for page in {pages[side] for side in (claim_id, *rivals)}}
    texts = dict(before)
    for loser in removes:
        texts[pages[loser]] = edits.remove_claim(texts[pages[loser]], pages[loser], loser)
    if claim_id in kept:
        texts[pages[claim_id]] = edits.set_disputes(texts[pages[claim_id]], pages[claim_id], claim_id, [])
    change = changes.new_id(repo)
    every = "both claims" if len(kept) + len(removes) == 2 else f"all {len(kept) + len(removes)} claims"
    if not removes or not kept:
        summary = f"Settled a dispute: {'removed' if removes else 'kept'} {every}"
    else:
        summary = f"Settled a dispute: kept {'one claim' if len(kept) == 1 else f'{len(kept)} claims'}, removed {'one' if len(removes) == 1 else len(removes)}"
    trailers = [f"Knowr-Change: {change}", "Knowr-Ops: settle_dispute=1" + (f", remove_claim={len(removes)}" if removes else "")]
    trailers += [f"Knowr-Settled: {side} {pages[side]}" for side in kept]
    trailers += [f"Knowr-Remove: {loser}: {reason}" for loser, reason in removes.items()]
    files = {page: text.encode("utf-8") for page, text in texts.items() if text != before[page]}
    commit = repo.make_commit(main, files, summary + "\n\n" + "\n".join([*trailers, decision]) + "\n", now.replace(microsecond=0).isoformat())
    review.fast_forward(space, commit)
    return {"change": change, "kept": kept, "removed": list(removes), "pages": sorted(before), "commit": commit}


def _end_disputes(space: Space, pages: dict[str, str], disputes: dict[str, list[str]], removed: set[str], now: datetime) -> dict[str, str]:
    """Ends each claim's dispute with claims that are gone, in one commit on main, and returns those claims, each with its
    page. The caller holds the write lock."""
    repo = space.repo
    main = repo.resolve(changes.MAIN)
    assert main is not None
    texts: dict[str, str] = {}
    lines: list[str] = []
    ended: dict[str, str] = {}
    for claim_id, others in disputes.items():
        gone = [other for other in others if other not in pages or other in removed]
        if not gone:
            continue
        page = pages[claim_id]
        text = texts[page] if page in texts else repo.show(main, page).decode("utf-8")
        try:
            texts[page] = edits.set_disputes(text, page, claim_id, [other for other in others if other not in gone])
        except EditError as error:
            log.warning("settle: space %s: can't end the dispute of claim %s: %s", space.name, claim_id, error)
            continue
        lines.append(f"{claim_id} no longer disputes {', '.join(gone)}, which {'is' if len(gone) == 1 else 'are'} gone")
        ended[claim_id] = page
    if lines:
        message = "knowr: end disputes\n\n" + "\n".join(lines) + f"\n\n{changes.AUTO_DECISION}\n"
        commit = repo.make_commit(main, {page: text.encode("utf-8") for page, text in texts.items()}, message, now.replace(microsecond=0).isoformat())
        review.fast_forward(space, commit)
    return ended


def decide(space: Space, index: Index, claim_id: str, keep: list[str], remove: list[str], name: str, reason: str = "") -> dict:
    """Settles the dispute a claim marks, as a person chose, as a change of its own on main: the claims in keep stay and
    those in remove go. Together they name every claim in the dispute, so one that changed since it was shown is refused."""
    if both := set(keep) & set(remove):
        raise ReviewError(400, f"{', '.join(sorted(both))} can't be both kept and removed")
    reason = one_line(reason)
    if len(reason) > review.REASON_LIMIT:
        raise ReviewError(400, f"the reason is {len(reason)} characters; the most is {review.REASON_LIMIT}")
    with index.reading() as snapshot:
        pages = dict(snapshot.con.execute("SELECT claim_id, page FROM current_claim").fetchall())
    repo = space.repo
    with repo.write_lock():
        main = repo.resolve(changes.MAIN)
        assert main is not None
        texts = {path: repo.show(main, path).decode("utf-8") for path in set(pages.values()) if repo.tree(main, [path])}
        marked = [claim for claim in parse_page(texts.get(pages.get(claim_id, ""), ""), pages.get(claim_id, "")).claims if claim.id == claim_id]
        rivals = [rival for claim in marked if claim.footnote for rival in claim.footnote.disputes if pages.get(rival) in texts]
        if not rivals:
            raise ReviewError(409, f"claim {claim_id} isn't disputing another claim now")
        sides = [claim_id, *rivals]
        if {*keep, *remove} != set(sides):
            raise ReviewError(409, f"the dispute is between {', '.join(sides)} now, so keep and remove must name each of them")
        stay = ", ".join(side for side in sides if side in keep)
        why = f"settled by {one_line(name)}" + (f": {reason}" if reason else "")
        removes = {side: f"lost a dispute with {stay}, {why}" if stay else f"removed with every claim in its dispute, {why}" for side in sides if side in remove}
        try:
            return _settle(space, pages, claim_id, rivals, removes, f"Knowr-Decision: {why}", datetime.now().astimezone())
        except EditError as error:
            raise ReviewError(409, str(error)) from None


def upkeep(space: Space, index: Index, now: datetime | None = None) -> dict:
    """One round of upkeep for a space: disputes settled by time, or over since a claim in them is gone, then waiting
    changes past apply_after."""
    over: dict[str, str] = {}
    settled = settle_disputes(space, index, now, over)
    expired = waiting.expire(space, now)
    return {"settled": settled, "over": over, "expired": expired}
