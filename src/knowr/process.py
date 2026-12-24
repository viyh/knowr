"""Processing a change: hand out a worksheet, check the operations that come back, and commit them to the
change's branch with the approval rules' decision.

The source commit is rebuilt on the worksheet's base, with lines skipped as secret redacted, and the page
changes go in a second commit on top. Unprocessed branches are never pushed, so rewriting them is safe. After a
redaction, the unredacted original is purged from git and the index is rebuilt in a new file.
"""

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from knowr import edits, intake, approvals, changes, resolve, review, secrets
from knowr.git import GitError, Repo
from knowr.index import Index, local_time
from knowr.instance import Space, is_page_path
from knowr.operations import Applied, Base, OperationError, Problem, apply_operations, failures, keep_passing, keep_sources, missed, tidy, validate
from knowr.pages import page_kind, parse_page
from knowr.approvals import RANK, ClaimInfo, Decision
from knowr.worksheets import INSTRUCTIONS, Worksheet, Worksheets, build, envelope_path

log = logging.getLogger("knowr.process")

REDACTED = "[redacted: secret]"
AUTO_DECISION = "Knowr-Decision: auto"
# Each current claim, with the date of its newest source (when the vacuum saw the file last modified, or else
# when knowr received it), the files its sources are versions of, where each source came from (its file, or else
# the source), the tokens that sent them ('' for none), and when each was last modified, or else received. Sources of
# what a claim keeps from the one it replaced don't count as its own.
CLAIMS = """
SELECT v.claim_id, v.strength, v.valid_from, v.recorded_from,
    max(coalesce(left(r.origin_modified_at, 10), left(r.received_at, 10))),
    list(DISTINCT r.origin_path) FILTER (WHERE r.origin_path IS NOT NULL),
    list(DISTINCT coalesce(r.origin_path, s.raw_path)) FILTER (WHERE s.raw_path IS NOT NULL),
    list(DISTINCT coalesce(r.token, '')) FILTER (WHERE s.raw_path IS NOT NULL),
    list(DISTINCT coalesce(r.origin_modified_at, r.received_at)) FILTER (WHERE s.raw_path IS NOT NULL)
FROM fact_claim_version v
LEFT JOIN claim_source s ON s.claim_id = v.claim_id AND NOT s.kept
LEFT JOIN raw_source r ON r.path = s.raw_path
WHERE v.status = 'current' AND v.recorded_to IS NULL
GROUP BY ALL
"""


class ProcessError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def worksheet(index: Index, worksheets: Worksheets, change: str | None = None) -> Worksheet | None:
    """A new worksheet for an unprocessed change, or for the oldest one; None when nothing is unprocessed."""
    with index.reading() as snapshot:
        sheet = build(snapshot, worksheets.new_id(), change)
    if sheet is not None:
        worksheets.add(sheet)
    return sheet


def submit(space: Space, index: Index, worksheets: Worksheets, worksheet_id: str, submission: Any, agent: str | None = None) -> dict:
    """Checks a submission and, if it passes, commits it; returns the problems or what was committed."""
    sheet = worksheets.get(worksheet_id)
    if sheet is None or sheet.space != space.name:
        raise ProcessError(404, f"there's no worksheet {worksheet_id} in space {space.name}; ask for a new one")
    repo = space.repo
    with repo.write_lock():
        if repo.resolve(changes.UNPROCESSED_PREFIX + sheet.change) != sheet.head:
            raise ProcessError(409, f"change {sheet.change} changed or closed since worksheet {sheet.id}; ask for a new worksheet")
        with index.reading() as snapshot:
            config = snapshot.config
            claims = {
                row[0]: ClaimInfo(row[1], row[2], local_time(row[3]).date().isoformat(), row[4], frozenset(row[5] or ()), frozenset(row[6] or ()), frozenset(row[7] or ()), approvals.newest(row[8] or ()))
                for row in snapshot.con.execute(CLAIMS).fetchall()
            }
            taken = {row[0] for row in snapshot.con.execute("SELECT DISTINCT claim_id FROM fact_claim_version").fetchall()}
        tries = config["tell"]["max_submissions"]
        if sheet.submissions >= tries:
            raise ProcessError(409, f"worksheet {sheet.id} has had its {tries} tries; change {sheet.change} waits for review")
        sheet.submissions += 1
        base = Base.load(repo, sheet.base)
        extra = space.secret_rules
        scanner = secrets.scanner(space.cache, extra["rules"], extra["allow"])
        submission = tidy(submission, base, sheet)
        last = sheet.submissions >= tries
        problems = validate(sheet, submission, base, config, scanner.scan)
        dropped: list[tuple[dict, list[Problem]]] = []
        cleared = 0
        if problems and last:
            kept = keep_passing(sheet, submission, problems, base, config, scanner.scan)
            if kept is not None:
                (submission, dropped, cleared), problems = kept, []
                log.info(
                    "process: worksheet %s for change %s left out %d operation(s) and cleared %d skip note(s) on its last try",
                    sheet.id,
                    sheet.change,
                    len(dropped),
                    cleared,
                )
        unused = missed(submission, sheet, [operation for operation, _ in dropped])
        if not last:
            problems += unused
        if problems:
            left = tries - sheet.submissions
            kinds = Counter(problem.kind for problem in problems)
            sheet.failed += kinds
            log.info("process: worksheet %s for change %s failed %d check(s), %d tries left: %s", sheet.id, sheet.change, len(problems), left, failures(kinds))
            return {
                "schema": "knowr.process/0",
                "status": "invalid",
                "worksheet": sheet.id,
                "change": sheet.change,
                "problems": [problem.as_dict() for problem in problems],
                "tries_left": left,
                "failed": dict(sheet.failed),
            }
        taken |= set(base.claims) | _claims_on_open_branches(repo, sheet.change)
        source_commit, refs, envelopes = _source_commit(repo, sheet, submission["skipped"])
        ordered = sorted(refs.items(), key=lambda item: int(item[0][1:]))
        origins = {ref: (envelope.get("origin") or {}).get("path") or path for (ref, (path, _)), envelope in zip(ordered, envelopes)}
        senders = {ref: envelope.get("token") for (ref, _), envelope in zip(ordered, envelopes)}
        dates = {ref: approvals.newest([(envelope.get("origin") or {}).get("modified_at") or envelope.get("received_at")]) for (ref, _), envelope in zip(ordered, envelopes)}
        submission = {**submission, "operations": keep_sources(submission["operations"], sheet, base, repo)}
        resolved = resolve.resolve(submission["operations"], base, claims, space.approvals, space.members, senders, origins, dates)
        try:
            applied = apply_operations(base, resolved.operations, refs, lambda: edits.new_claim_id(taken))
        except OperationError:
            log.warning("process: change %s: the settled operations didn't apply, so they're applied as the agent sent them", sheet.change)
            resolved = resolve.Resolved(list(submission["operations"]))
            applied = apply_operations(base, resolved.operations, refs, lambda: edits.new_claim_id(taken))
        submission = {**submission, "operations": resolved.operations}
        own = {ref for ref, envelope in zip(sorted(refs, key=lambda ref: int(ref[1:])), envelopes) if approvals.own(space.approvals, envelope.get("origin"))}
        decision = _decide(space.approvals, submission, applied, base, claims, envelopes, config, own)
        wait = approvals.waits(space.approvals)
        extra = [("left_out", f"left out {_failed(len(dropped), 'operation')}")] if dropped else []
        extra += [("left_out", f"cleared {_failed(cleared, 'skip note')}")] if cleared else []
        extra += [("left_out", f"missed {_count(unused)}, neither cited nor skipped")] if unused else []
        extra += [("truncated", truncation(sheet.left_out))] if sheet.left_out else []
        if any(envelope.get("channel") == "share" for envelope in envelopes):
            extra.append(("share", approvals.SHARE))
        if decision.apply and any(wait[kind] for kind, _ in extra):
            decision = Decision(False, tuple(reason for _, reason in extra))
        elif extra:
            decision = Decision(decision.apply, (*(reason for _, reason in extra), *decision.reasons))
        if resolved.notes:
            decision = Decision(decision.apply, (*resolved.notes, *decision.reasons))
        message = _message(sheet, submission, applied, decision, envelopes, refs, agent, dropped, unused)
        files = {path: text.encode("utf-8") for path, text in applied.texts.items()}
        when = datetime.now().astimezone().replace(microsecond=0).isoformat()
        commit = repo.make_commit(source_commit, files, message, when)
        repo.update_ref(changes.UNPROCESSED_PREFIX + sheet.change, commit, sheet.head)
        status = "waiting"
        if decision.apply:
            try:
                commit, status = review.apply(space, sheet.change, commit, AUTO_DECISION).commit, "applied"
            except review.ReviewError as error:
                decision = Decision(False, (f"applying it automatically failed: {error.message}",))
                message = _message(sheet, submission, applied, decision, envelopes, refs, agent, dropped, unused)
                kept = repo.make_commit(source_commit, files, message, when)
                repo.update_ref(changes.UNPROCESSED_PREFIX + sheet.change, kept, commit)
                commit = kept
        if any(entry["reason"] == "secret" for entry in submission["skipped"]):
            repo.purge(changes.UNPROCESSED_PREFIX + sheet.change)
            index.rebuild()
            log.info("process: purged the unredacted source of change %s from git and the index", sheet.change)
        unprocessed = sum(1 for item in changes.open_changes(repo) if item.status == "unprocessed")
    log.info("process: change %s %s by worksheet %s (%s)", sheet.change, status, sheet.id, _ops(submission["operations"]))
    return {
        "schema": "knowr.process/0",
        "status": status,
        "worksheet": sheet.id,
        "change": sheet.change,
        "commit": commit,
        "approvals": decision.trailer(),
        "added": applied.added,
        "replaced": applied.replaced,
        "removed": sorted(applied.removed),
        "dropped": [_dropped(operation, found) for operation, found in dropped],
        "missed": [problem.field for problem in unused],
        "failed": dict(sheet.failed),
        "unprocessed": unprocessed,
    }


def _dropped(operation: Any, problems: list[Problem]) -> dict:
    """An operation left out on the last try, for the agent: what it was and why. It may be any shape the agent sent."""
    fields = operation if isinstance(operation, dict) else {}
    return {
        "op": _text_or_none(fields.get("op")),
        "page": _text_or_none(fields.get("page")),
        "claim": _text_or_none(fields.get("claim")),
        "problems": [{"field": problem.field, "message": problem.message} for problem in problems],
    }


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _named(operation: Any) -> str:
    """How to name an operation in a message, whatever shape the agent sent it in."""
    if not isinstance(operation, dict):
        return "an operation that isn't a JSON object"
    op = _text_or_none(operation.get("op")) or "an operation with no op"
    target = _text_or_none(operation.get("claim")) or _text_or_none(operation.get("page")) or ""
    return f"{op} {target}".rstrip()


def _claims_on_open_branches(repo: Repo, skip: str) -> set[str]:
    """Claim IDs on the pages that open changes touch, so a new ID never clashes with one waiting for review."""
    found: set[str] = set()
    for item in changes.open_changes(repo):
        if item.id == skip:
            continue
        changed = repo.run("diff", "--name-only", "--no-renames", f"{changes.MAIN}...{item.head}").splitlines()
        for path in changed:
            if is_page_path(path):
                try:
                    text = repo.show(item.head, path).decode("utf-8", "replace")
                except GitError:
                    continue
                found |= {claim.id for claim in parse_page(text, path).claims}
    return found


def _source_commit(repo: Repo, sheet: Worksheet, skipped: list[dict]) -> tuple[str, dict[str, tuple[str, int]], list[dict]]:
    """The change's source commit on the worksheet's base, with secret lines redacted; returns it, the
    worksheet refs mapped to the sources' paths (a redacted name can change), and the sources' envelopes."""
    head = sheet.head
    parent = repo.run("rev-parse", f"{head}^").strip()
    message, author_date, committer_date = repo.run("log", "-1", "--format=%B%x00%aI%x00%cI", head).rsplit("\0", 2)
    paths = [path for path in repo.run("diff", "--name-only", "--no-renames", parent, head).splitlines() if path]
    data: dict[str, bytes | None] = {path: repo.show(head, path) for path in paths}
    lines: dict[str, set[int]] = {}
    for entry in skipped:
        if entry["reason"] != "secret":
            continue
        if entry["source"] in sheet.referred:
            continue
        count = sheet.sources[entry["source"]][1]
        start, end = (entry["from"], entry["to"]) if entry["from"] is not None else (1, count)
        lines.setdefault(entry["source"], set()).update(range(start, end + 1))
    refs = dict(sheet.sources)
    if lines:
        taken = {item.path for item in changes.stored_sources(repo)}
        for ref, numbers in sorted(lines.items()):
            path, count = refs[ref]
            original = data[path]
            assert original is not None
            text = _redact(original.decode("utf-8"), numbers)
            envelope = json.loads(data[envelope_path(path)] or b"{}")
            raw = text.encode("utf-8")
            checksum = hashlib.sha256(raw).hexdigest()
            envelope["redacted_from"] = envelope.get("redacted_from") or envelope["sha256"]
            envelope["sha256"] = checksum
            new_path = path
            first = next((number for number, line in enumerate(original.decode("utf-8").split("\n"), start=1) if line.strip()), None)
            if envelope.get("origin") is None and first in numbers:
                received = datetime.fromisoformat(envelope["received_at"])
                new_path = intake.source_path(text, checksum, received, None, PurePosixPath(path).suffix.lstrip("."), taken)
                taken.add(new_path)
                data[path] = None
                data[envelope_path(path)] = None
            data[new_path] = raw
            data[envelope_path(new_path)] = (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()
            refs[ref] = (new_path, count)
            log.info("process: redacted %d lines of a source in change %s", len(numbers), sheet.change)
    envelopes = [
        json.loads((data[envelope_path(refs[ref][0])] if ref not in sheet.referred else repo.show(sheet.base, envelope_path(refs[ref][0]))) or b"{}")
        for ref in sorted(refs, key=lambda ref: int(ref[1:]))
    ]
    if parent == sheet.base and not lines:
        return head, refs, envelopes
    return repo.make_commit(sheet.base, data, message, author_date.strip(), committer_date.strip()), refs, envelopes


def _redact(text: str, numbers: set[int]) -> str:
    parts = text.split("\n")
    for number in numbers:
        if 1 <= number <= len(parts):
            parts[number - 1] = REDACTED + ("\r" if parts[number - 1].endswith("\r") else "")
    return "\n".join(parts)


def _knowr_wrote(entry: Mapping, lint: bool) -> bool:
    """Whether a skip is of lines knowr wrote itself: a lint source's task, which reads as instructions to an agent."""
    return lint and entry["reason"] == "instruction"


def _decide(
    approvals_doc: Mapping,
    submission: dict,
    applied: Applied,
    base: Base,
    claims: dict[str, ClaimInfo],
    envelopes: list[dict],
    config: dict,
    own: set[str],
) -> Decision:
    """The approval rules decision for a submission; own names the worksheet refs of sources that are the user's own files."""
    kinds = {path: page_kind(path) for path in applied.texts}
    trust = min((envelope.get("trust", "imported") for envelope in envelopes), key=lambda value: RANK.get(value, 0))
    from_vacuum = any(envelope.get("channel") == "vacuum" for envelope in envelopes)
    lint = {f"s{number}" for number, envelope in enumerate(envelopes, 1) if envelope.get("channel") == "lint"}
    skipped = [{**entry, "own": entry["source"] in own} for entry in submission["skipped"] if not _knowr_wrote(entry, entry["source"] in lint)]
    files = {f"s{number}": (envelope.get("origin") or {}).get("path") for number, envelope in enumerate(envelopes, 1)}
    tools = {(envelope.get("origin") or {}).get("tool") for envelope in envelopes}
    return approvals.decide(approvals_doc, submission["operations"], kinds, claims, trust, from_vacuum, config["tell"]["vacuum_action"], skipped, files, tools)


def _message(
    sheet: Worksheet,
    submission: dict,
    applied: Applied,
    decision: Decision,
    envelopes: list[dict],
    refs: dict[str, tuple[str, int]],
    agent: str | None,
    dropped: Sequence[tuple[dict, list[Problem]]] = (),
    unused: Sequence[Problem] = (),
) -> str:
    """The page commit's message: the summary, conflicts, skipped lines, operations left out, and missed lines for the
    reviewer, then trailers."""
    body = []
    for operation in submission["operations"]:
        if operation["op"] == "flag_conflict":
            named = ", ".join(operation["claims"]) or "no existing claim"
            body.append(f"Conflict with {named}: {_one_line(operation['note'])}")
            if operation["text"]:
                body.append(f"  Proposed: {_one_line(operation['text'])} ({_cite(operation['sources'], refs)})")
    for entry in submission["skipped"]:
        path = refs[entry["source"]][0]
        where = path if entry["from"] is None else f"{path}#L{entry['from']}-{entry['to']}"
        body.append(f"Skipped {where} as {entry['reason']}" + (f": {_one_line(entry['note'])}" if entry["note"] else ""))
    body += [_left_out(operation, problems, refs) for operation, problems in dropped]
    for problem in unused:
        ref, _, lines = problem.field.partition("#")
        body.append(f"Missed {refs[ref][0]}#{lines}: {problem.message}")
    first = envelopes[0] if envelopes else {}
    channel = first.get("channel", "unknown") + (f" ({first['client']})" if first.get("client") else "")
    trust = min((envelope.get("trust", "imported") for envelope in envelopes), key=lambda value: RANK.get(value, 0)) if envelopes else "imported"
    own = [envelope for ref, envelope in zip(sorted(refs, key=lambda ref: int(ref[1:])), envelopes) if ref not in sheet.referred]
    trailers = [f"Knowr-Source: sha256:{envelope['sha256']}" for envelope in own]
    trailers += [
        f"Knowr-Worksheet: {sheet.id}",
        f"Knowr-Base: {sheet.base}",
        f"Knowr-Channel: {channel}",
        f"Knowr-Trust: {trust}",
    ]
    if agent:
        trailers.append(f"Knowr-Agent: {_one_line(agent)}")
    trailers += [
        f"Knowr-Instructions: {INSTRUCTIONS}",
        f"Knowr-Ops: {_ops(submission['operations'])}",
        f"Knowr-Approvals: {decision.trailer()}",
    ]
    trailers += [f"Knowr-Remove: {claim_id}: {_one_line(reason)}" for claim_id, reason in applied.removed.items()]
    parts = [submission["summary"].strip()]
    if body:
        parts.append("\n".join(body))
    parts.append("\n".join(trailers))
    return "\n\n".join(parts) + "\n"


def _left_out(operation: Any, problems: list[Problem], refs: dict[str, tuple[str, int]]) -> str:
    """A line for an operation left out on the last try, whatever shape the agent sent it in. Its text and problems
    are withheld when one of them is about a secret, so a secret value never reaches the message."""
    line = f"Left out {_named(operation)}"
    if not problems:
        return line + ": nothing left adds to this page"
    if any(problem.secret for problem in problems):
        return line + f": withheld, it touched a secret ({', '.join(dict.fromkeys(problem.field for problem in problems))})"
    fields = operation if isinstance(operation, dict) else {}
    if isinstance(fields.get("text"), str):
        line += f": {_one_line(fields['text'])}"
    listed = fields.get("sources")
    sources = [
        source
        for source in (listed if isinstance(listed, list) else [])
        if isinstance(source, dict) and source.get("source") in refs and isinstance(source.get("from"), int) and isinstance(source.get("to"), int)
    ]
    if sources:
        line += f" ({_cite(sources, refs)})"
    return line + "\n  " + "\n  ".join(f"{problem.field}: {_one_line(problem.message)}" for problem in problems)


def truncation(count: int) -> str:
    """The reason recorded when the worksheet's budget left out claims tied to its sources."""
    return f"{TRUNCATED}{count} claim{'' if count == 1 else 's'} tied to its sources"


def _failed(count: int, thing: str) -> str:
    return f"1 {thing} that failed its checks" if count == 1 else f"{count} {thing}s that failed their checks"


def _count(unused: Sequence[Problem]) -> str:
    """How many places in the sources the submission missed."""
    return "1 passage" if len(unused) == 1 else f"{len(unused)} passages"


def _ops(operations: list[dict]) -> str:
    counts: dict[str, int] = {}
    for operation in operations:
        counts[operation["op"]] = counts.get(operation["op"], 0) + 1
    return ", ".join(f"{op}={count}" for op, count in counts.items()) or "none"


def _cite(sources: list[dict], refs: dict[str, tuple[str, int]]) -> str:
    return ", ".join(f"{refs[source['source']][0]}#L{source['from']}-{source['to']}" for source in sources)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def problems_text(problems: list[Problem]) -> str:
    return "\n".join(f"operation {p.index}, {p.field}: {p.message}" if p.index is not None else f"{p.field}: {p.message}" for p in problems)


CARRIED = (
    ("replaces ", "stronger_claim"),
    ("removes ", "removal"),
    (approvals.LATE, "late_fact"),
    (approvals.SHARE, "share"),
)
LEFT_OUT = ("left out ", "cleared ", "missed ")
TRUNCATED = "the worksheet's budget left out "


def recheck(space: Space, dry_run: bool = False) -> list[dict]:
    """Decides each waiting change again under the space's approval rules and config as they are now, from what its page
    commit records: the operations' names, the lines skipped, the pages it changes and their kinds, and the
    reasons that depended on claims as they stood. One that now passes applies; one still waiting gets its new
    reasons. With dry_run, nothing changes."""
    repo = space.repo
    results = []
    with repo.write_lock():
        for item in review.summary(repo):
            if item["status"] != "waiting":
                continue
            shown = review.detail(repo, item["change"])
            decision = _redecide(space.approvals, space.config, shown)
            result = {"change": item["change"], "summary": shown["summary"], "was": item["approvals"], "now": decision.trailer(), "status": "waiting"}
            if decision.apply:
                result["status"] = "applied"
            if dry_run or decision.trailer() == item["approvals"]:
                result["changed"] = decision.trailer() != item["approvals"]
                results.append(result)
                continue
            head = _restamp(repo, item["change"], shown["head"], decision)
            if decision.apply:
                try:
                    review.apply(space, item["change"], head, AUTO_DECISION)
                except review.ReviewError as error:
                    failed = Decision(False, (f"applying it automatically failed: {error.message}",))
                    _restamp(repo, item["change"], head, failed)
                    result.update(status="waiting", now=failed.trailer())
            result["changed"] = True
            log.info("recheck: change %s %s (was %s)", item["change"], result["now"], item["approvals"])
            results.append(result)
    return results


def held(space: Space, item: Mapping) -> bool:
    """Whether a waiting change, as review.summary lists it, waits for a person however long that is."""
    return approvals.held(space.approvals, item["approvals"].partition("(")[2].split("; "))


def expire(space: Space, now: datetime | None = None) -> list[dict]:
    """Applies each waiting change that has waited longer than apply_after, whatever it waited for, with its reasons kept as
    notes, but one that waits for a person however long that is. One whose apply failed, or fails now, goes back to be
    processed again."""
    setting = space.approvals.get("apply_after", "1d")
    wait = approvals.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    repo = space.repo
    results = []
    with repo.write_lock():
        for item in review.summary(repo):
            if item["status"] != "waiting" or held(space, item) or (now - datetime.fromisoformat(item["updated"])).total_seconds() < wait:
                continue
            shown = review.detail(repo, item["change"])
            result = {"change": item["change"], "summary": shown["summary"], "was": item["approvals"]}
            if not any(reason.startswith("applying it automatically failed") for reason in shown["reasons"]):
                decision = Decision(True, (f"waited past apply_after ({setting})", *shown["reasons"]))
                head = _restamp(repo, item["change"], shown["head"], decision)
                try:
                    review.apply(space, item["change"], head, AUTO_DECISION)
                    results.append({**result, "status": "applied", "now": decision.trailer()})
                    log.info("expire: change %s applied after waiting past apply_after (was %s)", item["change"], item["approvals"])
                    continue
                except review.ReviewError:
                    shown = review.detail(repo, item["change"])
            processed = review._page_commit(repo, shown["head"])
            if processed is not None:
                repo.update_ref(changes.UNPROCESSED_PREFIX + item["change"], repo.run("rev-parse", f"{processed}^").strip(), shown["head"])
            results.append({**result, "status": "unprocessed", "now": "unprocessed (waited past apply_after and couldn't apply, so it's processed again)"})
            log.info("expire: change %s waited past apply_after and couldn't apply; it's unprocessed again", item["change"])
    return results


def _redecide(approvals_doc: Mapping, config: Mapping, shown: dict) -> Decision:
    """The decision for a processed change under the given approval rules and config, from what its page commit records."""
    stored = shown["message"] or ""
    counts = next((line.removeprefix("Knowr-Ops: ") for line in stored.splitlines() if line.startswith("Knowr-Ops: ")), "")
    operations = [part.partition("=")[0] for part in counts.split(", ") if "=" in part]
    left = [("left_out", reason) for reason in shown["reasons"] if reason.startswith(LEFT_OUT)]
    left += [("truncated", reason) for reason in shown["reasons"] if reason.startswith(TRUNCATED)]
    conflict = approvals.CONFLICT if approvals.waits(approvals_doc)["conflict"] else approvals.CONFLICT_NOTE
    found = left + ([("conflict", conflict)] if "flag_conflict" in operations else [])
    found += [(kind, reason) for reason in shown["reasons"] for prefix, kind in CARRIED if reason.startswith(prefix)]
    origins = {entry["path"]: entry["origin"] for entry in shown["sources"]}
    lint = {entry["path"] for entry in shown["sources"] if entry["channel"] == "lint"}
    skipped = []
    for note in shown["notes"]:
        if note.startswith("Skipped ") and " as " in note:
            where, _, rest = note.removeprefix("Skipped ").partition(" as ")
            path = where.split("#", 1)[0]
            entry = {"reason": rest.split(":", 1)[0], "own": approvals.own(approvals_doc, origins.get(path))}
            if not _knowr_wrote(entry, path in lint):
                skipped.append(entry)
    found += approvals.skips(skipped)
    pages = {change["page"]: change["kind"] for change in shown["pages"] if change["kind"]}
    found += approvals.project_rules({(entry["origin"] or {}).get("tool") for entry in shown["sources"]}, pages)
    from_vacuum = any(entry["channel"] == "vacuum" for entry in shown["sources"])
    return approvals.conclude(approvals_doc, found, operations, pages, from_vacuum, config["tell"]["vacuum_action"])


def _restamp(repo: Repo, change_id: str, head: str, decision: Decision) -> str:
    """Replaces the page commit's Knowr-Approvals trailer with the decision, keeping its tree, parent, and date."""
    message, date = repo.run("log", "-1", "--format=%B%x00%aI", head).rsplit("\0", 1)
    lines = [f"Knowr-Approvals: {decision.trailer()}" if line.startswith("Knowr-Approvals: ") else line for line in message.rstrip("\n").splitlines()]
    tree = repo.run("rev-parse", f"{head}^{{tree}}").strip()
    parent = repo.run("rev-parse", f"{head}^").strip()
    commit = repo.run("commit-tree", tree, "-p", parent, input="\n".join(lines) + "\n", env={"GIT_AUTHOR_DATE": date.strip()}).strip()
    repo.update_ref(changes.UNPROCESSED_PREFIX + change_id, commit, head)
    return commit
