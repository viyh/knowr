"""Distilling a change: hand out a worksheet, check the operations that come back, and commit them to the
change's branch with the approval rules' decision.

The source commit is rebuilt on the worksheet's base, with lines skipped as secret redacted, and the page
changes go in a second commit on top. Queued branches are never pushed, so rewriting them is safe. After a
redaction, the unredacted original is purged from git and the index is rebuilt in a new file.
"""

import contextlib
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from knowr import __version__, approvals, changes, close, defrag, edits, follow, intake, projects, resolve, review, secrets
from knowr.approvals import RANK, ClaimInfo, Decision
from knowr.changes import AUTO_DECISION, file_of
from knowr.claims import claim_info
from knowr.git import GitError, Repo
from knowr.index import Index
from knowr.instance import Space, is_page_path
from knowr.meaning import Unavailable
from knowr.operations import Applied, Base, OperationError, Problem, apply_operations, content_lines, failures, keep_passing, keep_sources, missed, source_lines, tidy, validate
from knowr.pages import Page, claim_kind, page_kind, parse_page
from knowr.users import sender
from knowr.words import one_line, plural
from knowr.worksheets import Worksheet, WorksheetError, Worksheets, build, passages

log = logging.getLogger("knowr.distill")
REDACTED = "[redacted: secret]"
class DistillError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def worksheet(index: Index, worksheets: Worksheets, change: str | None = None, shared: Iterable[str] = ()) -> Worksheet | None:
    """A new worksheet for a queued change, or for the oldest one; None when nothing is queued. shared names the
    projects that what the space knows is shared for."""
    with index.reading() as snapshot:
        sheet = build(snapshot, worksheets.new_id(), change, facts=claim_info(snapshot.con, index.space.approvals, index.space.senders), shared=shared)
        indexed = snapshot.vectors
    model = index.model()
    if sheet is not None and sheet.group is None and model and indexed == model.name:
        with contextlib.suppress(Unavailable, WorksheetError):
            vectors = model.passages(passages(sheet.document))
            with index.reading() as snapshot:
                sheet = build(snapshot, sheet.id, sheet.change, vectors, model.cutoff(False), shared=shared) or sheet
    if sheet is not None:
        if sheet.group is not None and sheet.group.kind == "gather":
            with index.reading() as snapshot:
                sheet.document["apart"] = sorted(sorted(pair) for pair in defrag.past(index.space, defrag.earlier(snapshot.con)).apart)
        worksheets.add(sheet)
    return sheet


def join_pages(space: Space, index: Index, worksheets: Worksheets, agent: str | None = None) -> list[str]:
    """Joins the pages that gathers put together, each subject in a change of its own, without a model. Returns the
    changes that distilled."""
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT change, blob FROM raw_source WHERE channel = ? AND status = 'queued'", [defrag.CHANNEL]).fetchall()
        texts = space.repo.read_blobs([blob for _, blob in rows])
    done = []
    for change, blob in rows:
        group = close.read(texts[blob].decode("utf-8", "replace"))
        if group is None or group.kind != "join":
            continue
        try:
            sheet = worksheet(index, worksheets, change)
            assert sheet is not None
            submit(space, index, worksheets, sheet.id, None, agent)
        except (DistillError, WorksheetError, review.ReviewError) as error:
            log.warning("distill: change %s couldn't join its pages: %s", change, error)
            continue
        done.append(change)
    return done


def submit(space: Space, index: Index, worksheets: Worksheets, worksheet_id: str, submission: Any, agent: str | None = None) -> dict:
    """Checks a submission and, if it passes, commits it; returns the problems or what was committed. The answer for a
    join is always the one knowr works out, without the claims that can't move."""
    sheet = worksheets.get(worksheet_id)
    if sheet is None or sheet.space != space.id:
        raise DistillError(404, f"there's no worksheet {worksheet_id} in space {space.name}; ask for a new one")
    with space.repo.write_lock():
        if space.repo.resolve(changes.QUEUED_PREFIX + sheet.change) != sheet.head:
            raise DistillError(409, f"change {sheet.change} changed or closed since worksheet {sheet.id}; ask for a new worksheet")
        attempt = Attempt(space, index, sheet, agent)
        if problems := attempt.check(submission):
            return attempt.sent_back(problems)
        attempt.settle()
        attempt.decide()
        attempt.commit()
        queued = changes.queued(space.repo)
    log.info("distill: change %s %s by worksheet %s (%s)", sheet.change, attempt.status, sheet.id, _ops(attempt.submission["operations"]))
    joined: list[str] = []
    if sheet.group is not None and sheet.group.kind == "gather":
        attempt.queue_joins()
        joined = join_pages(space, index, worksheets, agent)
    return attempt.answer(joined, queued)


class Attempt:
    """A try at a worksheet, from the checks of its operations to their commit, under the space's write lock."""

    def __init__(self, space: Space, index: Index, sheet: Worksheet, agent: str | None):
        self.space, self.index, self.sheet, self.agent = space, index, sheet, agent
        self.defrag = sheet.group.kind if sheet.group is not None else None
        """What kind of defrag the worksheet is for, if it's for one."""
        with index.reading() as snapshot:
            self.config = snapshot.config
            self.claims = claim_info(snapshot.con, space.approvals, space.senders)
            self.rules = projects.rules(snapshot.con, approvals.user_files(space.approvals))
            self.taken = {row[0] for row in snapshot.con.execute("SELECT DISTINCT claim_id FROM fact_claim_version").fetchall()}
        self.tries = self.config["tell"]["max_submissions"]
        if sheet.submissions >= self.tries:
            raise DistillError(409, f"worksheet {sheet.id} has had its {self.tries} tries; change {sheet.change} waits for review")
        sheet.submissions += 1
        self.base = Base.load(space.repo, sheet.base, sheet.starts)
        self.dropped: list[tuple[dict, list[Problem]]] = []
        """The operations left out on the last try, with their problems."""
        self.cleared = 0
        """How many skip notes were cleared on the last try."""

    def check(self, submission: Any) -> list[Problem]:
        """Tidies and checks a submission, and returns its problems. On the last try, what has problems is left out
        instead, unless nothing is left."""
        sheet, base, config, ours = self.sheet, self.base, self.config, self.defrag is not None
        scan = secrets.scanner(self.space.cache, self.space.secret_rules["rules"], self.space.secret_rules["allow"]).scan
        if self.defrag == "join":
            submission = defrag.join_answer(sheet, base)
        submission = (defrag.tidy if ours else tidy)(submission, base, sheet)
        last = self.defrag == "join" or sheet.submissions >= self.tries
        problems = (defrag.check if ours else validate)(sheet, submission, base, config, scan)
        if problems and last:
            kept = (defrag.keep_passing if ours else keep_passing)(sheet, submission, problems, base, config, scan)
            if kept is not None:
                (submission, self.dropped, self.cleared), problems = kept, []
                log.info(
                    "distill: worksheet %s for change %s left out %d operation(s) and cleared %d skip note(s) on its last try",
                    sheet.id, sheet.change, len(self.dropped), self.cleared,
                )  # fmt: skip
        self.unused = missed(submission, sheet, [operation for operation, _ in self.dropped])
        if not last:
            problems += self.unused
        if not problems and sheet.submissions == 1 and not last:
            operations = submission["operations"]
            problems = defrag.second_look(operations, base, sheet, config["defrag"]["page_size"]) if ours else second_look(operations, base, sheet)
        if not problems:
            if self.defrag == "organize":
                submission = defrag.spread(submission, base, sheet, config["defrag"]["page_size"])
            submission.setdefault("skipped", [])
        self.submission = submission
        return problems

    def sent_back(self, problems: list[Problem]) -> dict:
        """The answer for a submission with problems."""
        sheet, left = self.sheet, self.tries - self.sheet.submissions
        kinds = Counter(problem.kind for problem in problems)
        sheet.failed += kinds
        log.info("distill: worksheet %s for change %s failed %d check(s), %d tries left: %s", sheet.id, sheet.change, len(problems), left, failures(kinds))
        return {
            "schema": "knowr.distill/0",
            "status": "invalid",
            "worksheet": sheet.id,
            "change": sheet.change,
            "problems": [problem.as_dict() for problem in problems],
            "tries_left": left,
            "failed": dict(sheet.failed),
        }

    def settle(self) -> None:
        """Rewrites the operations as the approval rules and the claims' sources have it, and applies them to the pages."""
        space, sheet, base = self.space, self.sheet, self.base
        self.taken |= set(base.claims) | _claims_on_open_branches(space.repo, sheet.change)
        self.source_commit, self.refs, self.envelopes = _source_commit(space.repo, sheet, self.submission["skipped"])
        operations = self.submission["operations"]
        if self.defrag is None:
            operations = keep_sources(operations, sheet, base, space.repo)
        allowed = self._refs(lambda envelope: approvals.sets_rules(envelope) or envelope.get("channel") in intake.OWN_CHANNELS)
        files = self._refs(lambda envelope: _origin(envelope).get("label") in approvals.user_files(space.approvals))
        permitted = resolve.permitted(operations, base, self.claims, allowed, files, lambda sources: cited_words(sheet, sources), approvals.waits(space.approvals)["conflict"])
        resolved, self.applied = self._settle_defrag(permitted) if self.defrag else self._settle_sources(permitted)
        self.notes = resolved.notes
        self.submission = {**self.submission, "operations": resolved.operations}

    def _settle_defrag(self, resolved: resolve.Resolved) -> tuple[resolve.Resolved, Applied]:
        if self.defrag == "check":
            resolved.operations, notes = follow.as_applied(resolved.operations, self.claims, lambda first, other: defrag.apart(self.rules, first, other))
            resolved.notes += notes
        return resolved, Applied() if self.defrag == "gather" else defrag.apply(self.base, resolved.operations, self._new_id)

    def _settle_sources(self, permitted: resolve.Resolved) -> tuple[resolve.Resolved, Applied]:
        """Settles the disputes that the approval rules decide. If that can't be applied, the agent's own operations are."""
        space, base, envelopes = self.space, self.base, self.envelopes
        origins = {ref: _origin(envelope).get("path") or self.refs[ref][0] for ref, envelope in envelopes.items()}
        senders = {ref: space.senders.who(sender(envelope)) for ref, envelope in envelopes.items()}
        dates = {ref: approvals.newest([_origin(envelope).get("modified_at") or envelope.get("received_at")]) for ref, envelope in envelopes.items()}
        yours = self._refs(lambda envelope: approvals.yours(space.approvals, envelope))
        folders = {ref: envelope["origin"].get("project") for ref, envelope in envelopes.items() if _origin(envelope).get("preset") == approvals.PROJECTS}
        resolved = resolve.resolve(permitted.operations, base, self.claims, space.approvals, space.senders.priorities, senders, origins, dates, yours, folders)
        try:
            applied = apply_operations(base, resolved.operations, self.refs, self._new_id)
        except OperationError:
            log.warning("distill: change %s: the settled operations didn't apply, so they're applied as the agent sent them", self.sheet.change)
            return permitted, apply_operations(base, permitted.operations, self.refs, self._new_id)
        resolved.notes = [*permitted.notes, *resolved.notes]
        return resolved, applied

    def _refs(self, wanted: Callable[[dict], bool]) -> set[str]:
        """The worksheet refs of the sources whose envelopes are wanted."""
        return {ref for ref, envelope in self.envelopes.items() if wanted(envelope)}

    def _new_id(self) -> str:
        return edits.new_claim_id(self.taken)

    def decide(self) -> None:
        """Works out whether the change applies on its own, with the reasons."""
        own = self._refs(lambda envelope: approvals.own(self.space.approvals, envelope.get("origin")))
        decision = _decide(self.space.approvals, self.submission, self.applied, self.base, self.claims, self.envelopes, self.config, own)
        found = self._findings()
        reasons = tuple(reason for _, reason in found)
        wait = approvals.waits(self.space.approvals)
        if decision.apply and any(wait[kind] for kind, _ in found):
            decision = Decision(False, reasons)
        else:
            decision = Decision(decision.apply, (*reasons, *decision.reasons))
        self.decision = Decision(decision.apply, (*self.notes, *decision.reasons))

    def _findings(self) -> list[tuple[str, str]]:
        """What a reviewer should know of besides the operations: the approval rule that says whether each waits, and the reason."""
        ours, found = self.defrag is not None, []
        if self.dropped and not ours:
            found.append(("left_out", f"left out {_failed(len(self.dropped), 'operation')}"))
        if ours:
            found += [("merge", reason) for reason in defrag.losses(self.submission["operations"], self.base)]
        if self.cleared:
            found.append(("left_out", f"cleared {_failed(self.cleared, 'skip note')}"))
        if self.unused:
            found.append(("left_out", f"missed {plural(len(self.unused), 'passage')}, neither cited nor skipped"))
        if self.sheet.left_out:
            found.append(("truncated", truncation(self.sheet.left_out)))
        if any(envelope.get("channel") == "share" for envelope in self.envelopes.values()):
            found.append(("share", approvals.SHARE))
        return found

    def commit(self) -> None:
        """Commits the pages to the change's branch, and applies the change if that's the decision. A redacted source's
        original is purged."""
        repo, branch = self.space.repo, changes.QUEUED_PREFIX + self.sheet.change
        when = datetime.now().astimezone().replace(microsecond=0).isoformat()
        self.status, self.made = "waiting", self._commit_pages(when)
        repo.update_ref(branch, self.made, self.sheet.head)
        if self.decision.apply:
            try:
                self.made, self.status = review.apply(self.space, self.sheet.change, self.made, AUTO_DECISION).commit, "applied"
            except review.ReviewError as error:
                self.decision = Decision(False, (f"applying it automatically failed: {error.message}",))
                before, self.made = self.made, self._commit_pages(when)
                repo.update_ref(branch, self.made, before)
        if any(entry["reason"] == "secret" for entry in self.submission["skipped"]):
            repo.purge(branch)
            self.index.rebuild()
            log.info("distill: purged the unredacted source of change %s from git and the index", self.sheet.change)

    def _commit_pages(self, when: str) -> str:
        files: dict[str, bytes | None] = {path: text.encode("utf-8") for path, text in self.applied.texts.items()} | dict.fromkeys(self.applied.gone)
        message = _message(self.sheet, self.submission, self.applied, self.decision, self.envelopes, self.refs, self.agent, self.dropped, self.unused)
        return self.space.repo.make_commit(self.source_commit, files, message, when)

    def queue_joins(self) -> None:
        """Queues a join for each subject that a gather put pages together for."""
        for operation in self.submission["operations"]:
            if not operation["pages"]:
                continue
            title = "" if operation["page"] in self.base.texts else operation["title"]
            group = close.Group("join", into=operation["page"], pages=tuple(operation["pages"]), title=title)
            intake.tell(self.space, group.text(), channel=defrag.CHANNEL, client=f"knowr defrag {__version__}")

    def answer(self, joined: list[str], queued: int) -> dict:
        """What was committed, for the agent."""
        return {
            "schema": "knowr.distill/0",
            "status": self.status,
            "worksheet": self.sheet.id,
            "change": self.sheet.change,
            "commit": self.made,
            "approvals": self.decision.trailer(),
            "added": self.applied.added,
            "replaced": self.applied.replaced,
            "removed": sorted(self.applied.removed),
            "pages": sorted({*self.applied.texts, *self.applied.gone}),
            "joined": joined,
            "dropped": [_dropped(operation, found) for operation, found in self.dropped],
            "missed": [problem.field for problem in self.unused],
            "failed": dict(self.sheet.failed),
            "queued": queued,
        }


def _origin(envelope: Mapping) -> Mapping:
    """Where a source came from; empty for one that isn't from a file."""
    return envelope.get("origin") or {}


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


def second_look(operations: Sequence[dict], base: Base, sheet: Worksheet) -> list[Problem]:
    """What a first try is sent back for once, though it can stay as it is: a line given as another source of a claim
    that has under half of its words, when no other operation uses the line."""
    uses = Counter((source["source"], line) for operation in operations for source in operation.get("sources") or () for line in range(source["from"], source["to"] + 1))
    found = []
    for index, operation in enumerate(operations):
        if operation["op"] != "add_source":
            continue
        text = next(claim.text for claim in base.pages[base.claims[operation["claim"]]].claims if claim.id == operation["claim"])
        for source in operation["sources"]:
            lines = source_lines(sheet, source["source"])
            for number in sorted(content_lines(lines) & set(range(source["from"], source["to"] + 1))):
                more = defrag.lost_words(text, [lines[number - 1]])
                if uses[source["source"], number] == 1 and 2 * len(more) > len(defrag.lost_words("", [lines[number - 1]])):
                    message = f"{source['source']}#L{number} also says: {', '.join(more)}. If that's something new, use add_claim for it. If the line says the same as {operation['claim']} in other words, keep this"
                    found.append(Problem(index, "sources", message, kind="unlike"))
    return found


def cited_words(sheet: Worksheet, sources: Sequence[Mapping]) -> str:
    """The lines that sources cite, as one line of text, without headings and list marks."""
    found = []
    for source in sources:
        lines = source_lines(sheet, source["source"])
        found += [follow.MARK.sub("", lines[number - 1]).strip() for number in sorted(content_lines(lines) & set(range(source["from"], source["to"] + 1)))]
    return " ".join(dict.fromkeys(found)).replace("[^", "[")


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


def _source_commit(repo: Repo, sheet: Worksheet, skipped: list[dict]) -> tuple[str, dict[str, tuple[str, int]], dict[str, dict]]:
    """The change's source commit on the worksheet's base, with secret lines redacted; returns it, the
    worksheet refs mapped to the sources' paths (a redacted name can change), and each ref's envelope."""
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
            envelope = json.loads(data[changes.envelope_path(path)] or b"{}")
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
                data[changes.envelope_path(path)] = None
            data[new_path] = raw
            data[changes.envelope_path(new_path)] = (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()
            refs[ref] = (new_path, count)
            log.info("distill: redacted %d lines of a source in change %s", len(numbers), sheet.change)
    envelopes = {
        ref: json.loads((data[changes.envelope_path(refs[ref][0])] if ref not in sheet.referred else repo.show(sheet.base, changes.envelope_path(refs[ref][0]))) or b"{}")
        for ref in sorted(refs, key=lambda ref: int(ref[1:]))
    }
    if parent == sheet.base and not lines:
        return head, refs, envelopes
    return repo.make_commit(sheet.base, data, message, author_date.strip(), committer_date.strip()), refs, envelopes


def _redact(text: str, numbers: set[int]) -> str:
    parts = text.split("\n")
    for number in numbers:
        if 1 <= number <= len(parts):
            parts[number - 1] = REDACTED + ("\r" if parts[number - 1].endswith("\r") else "")
    return "\n".join(parts)


def knowr_wrote(entry: Mapping, lint: bool) -> bool:
    """Whether a skip is of lines knowr wrote itself: a lint source's task, which reads as instructions to an agent."""
    return lint and entry["reason"] == "instruction"


def _decide(
    approvals_doc: Mapping,
    submission: dict,
    applied: Applied,
    base: Base,
    claims: dict[str, ClaimInfo],
    envelopes: dict[str, dict],
    config: dict,
    own: set[str],
) -> Decision:
    """The approval rules decision for a submission; own names the worksheet refs of sources that are the user's own files."""
    kinds = {path: page_kind(path) for path in (*applied.texts, *applied.gone)}
    from_vacuum = any(envelope.get("channel") == "vacuum" for envelope in envelopes.values())
    lint = {ref for ref, envelope in envelopes.items() if envelope.get("channel") == "lint"}
    skipped = [{**entry, "own": entry["source"] in own} for entry in submission["skipped"] if not knowr_wrote(entry, entry["source"] in lint)]
    files = {ref: f"{file[2]}:{file[1]}".removeprefix(":") for ref, envelope in envelopes.items() if (file := file_of(envelope))}
    origins = [envelope.get("origin") for envelope in envelopes.values()]
    moved = {claim_id for operation in submission["operations"] if operation["op"] in ("move_claims", "merge_claims") for claim_id in operation["claims"]}
    origins += [{"preset": approvals.PROJECTS, "project": project} for claim_id in moved if claim_id in claims for project in claims[claim_id].projects]
    sections = {part for path, text in applied.texts.items() for part in _section_kinds(base.pages.get(path), parse_page(text, path).active())}
    sourced = {path for path, text in applied.texts.items() if path in base.pages and _says(base.pages[path]) == _says(parse_page(text, path).active())}
    return approvals.decide(approvals_doc, submission["operations"], kinds, claims, _trust(envelopes), from_vacuum, config["tell"]["vacuum_action"], skipped, files, origins, sections, sourced)


def _trust(envelopes: dict[str, dict]) -> str:
    """The least trust any of the sources has."""
    return min((envelope.get("trust", "imported") for envelope in envelopes.values()), key=lambda value: RANK.get(value, 0), default="imported")


def _says(page: Page) -> set[tuple[str, tuple[str, ...], str]]:
    return {(claim.id, claim.section, claim.text) for claim in page.claims}


def _section_kinds(before: Page | None, after: Page) -> set[tuple[str, str]]:
    """A page's path with each other kind that sections with changed claims count as."""
    old, new = _says(before) if before else set(), _says(after)
    return {(after.path, claim_kind(after.kind, section)) for _, section, _ in old ^ new} - {(after.path, after.kind)}


def _message(
    sheet: Worksheet,
    submission: dict,
    applied: Applied,
    decision: Decision,
    envelopes: dict[str, dict],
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
            body.append(f"Conflict with {named}: {one_line(operation['note'])}")
            if operation["text"]:
                body.append(f"  Proposed: {one_line(operation['text'])} ({_cite(operation['sources'], refs)})")
        if operation["op"] == "dispute_claims":
            body.append(f"Conflict between {' and '.join(operation['claims'])}: {one_line(operation['note'])}")
    for entry in submission["skipped"]:
        path = refs[entry["source"]][0]
        where = path if entry["from"] is None else f"{path}#L{entry['from']}-{entry['to']}"
        body.append(f"Skipped {where} as {entry['reason']}" + (f": {one_line(entry['note'])}" if entry["note"] else ""))
    body += [_left_out(operation, problems, refs) for operation, problems in dropped]
    for problem in unused:
        ref, _, lines = problem.field.partition("#")
        body.append(f"Missed {refs[ref][0]}#{lines}: {problem.message}")
    first = next(iter(envelopes.values()), {})
    channel = first.get("channel", "unknown") + (f" ({first['client']})" if first.get("client") else "")
    trailers = [f"Knowr-Source: sha256:{envelope['sha256']}" for ref, envelope in envelopes.items() if ref not in sheet.referred]
    trailers += [
        f"Knowr-Worksheet: {sheet.id}",
        f"Knowr-Base: {sheet.base}",
        f"Knowr-Channel: {channel}",
        f"Knowr-Trust: {_trust(envelopes)}",
    ]
    if agent:
        trailers.append(f"Knowr-Agent: {one_line(agent)}")
    trailers += [
        f"Knowr-Prompt: {sheet.document['prompt']}",
        f"Knowr-Ops: {_ops(submission['operations'])}",
        f"Knowr-Approvals: {decision.trailer()}",
    ]
    trailers += [f"Knowr-Remove: {claim_id}: {one_line(reason)}" for claim_id, reason in applied.removed.items()]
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
        line += f": {one_line(fields['text'])}"
    listed = fields.get("sources")
    sources = [
        source
        for source in (listed if isinstance(listed, list) else [])
        if isinstance(source, dict) and source.get("source") in refs and isinstance(source.get("from"), int) and isinstance(source.get("to"), int)
    ]
    if sources:
        line += f" ({_cite(sources, refs)})"
    return line + "\n  " + "\n  ".join(f"{problem.field}: {one_line(problem.message)}" for problem in problems)


def truncation(count: int) -> str:
    """The reason recorded when the worksheet's budget left out claims tied to its sources."""
    return f"{TRUNCATED}{plural(count, 'claim')} tied to its sources"


def _failed(count: int, thing: str) -> str:
    return f"1 {thing} that failed its checks" if count == 1 else f"{count} {thing}s that failed their checks"


def _ops(operations: list[dict]) -> str:
    return ", ".join(f"{op}={count}" for op, count in Counter(operation["op"] for operation in operations).items()) or "none"


def _cite(sources: list[dict], refs: dict[str, tuple[str, int]]) -> str:
    return ", ".join(f"{refs[source['source']][0]}#L{source['from']}-{source['to']}" for source in sources)


TRUNCATED = "the worksheet's budget left out "
