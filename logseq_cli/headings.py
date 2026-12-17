"""Headings on a page: compare them, find one, add one that is missing.

A heading is found by its text, not by a uuid, so two spellings of one heading
have to compare equal, and normalize_heading decides when they do. The
renderer asks the same question when it cuts out a section, which is why this
stands apart from the commands. find_or_create_heading writes: it appends, or
with ``keep_last`` goes before the empty blocks that end the page, and the API
proves the write. That is why this module imports strictinsert, and render and output,
which import this one, reach it too (no cycle: tests/test_package_layering.py).
"""

import re
import textwrap
from dataclasses import dataclass
from typing import NoReturn

from logseq_cli.blocktext import SplitBlockError, refuse_id_lines, refuse_split_block
from logseq_cli.notes import print_note
from logseq_cli.strictinsert import before_first_empty, first_empty_at_end
from logseq_cli.writerefused import AmbiguousTarget, HeadingInContent

# A line that is a Markdown heading. The one pattern in the package: render
# and the config suggestion ask the same question, and three patterns once
# disagreed on "#######" and on a tab after the hashes.
HEADING_LINE = re.compile(r"^#{1,6}[ \t]+")


class TitleHeadingOnly(Exception):
    """Content that was nothing but the page's title heading. Not a
    ValueError, like blocktext.SplitBlockError: it has to reach
    handle_connection_error, which reports it through fail() with
    ``reason: "empty_content"`` and the ``page``."""

    def __init__(self, page_name: str):
        super().__init__(
            f"The content is only the page's title heading '# {page_name}', "
            "which is dropped since the page shows its name: nothing would be "
            "written.")
        self.page = page_name


# The rule in --help, one wording for every option that takes a heading.
UNDER_HEADING_HELP = (
    "The heading is found at any depth on the page (plain text such as 'Notes' at the "
    "top level only), created if missing, with a note on stderr, and refused when "
    "several headings match.")
READ_HEADING_HELP = (
    "A heading ('## X') is found at any depth, plain text at the top level only. "
    "With several matches, all sections are shown, with a warning on stderr.")


def strip_title_heading(content: str, page_name: str) -> str:
    """Remove a leading '# PageName' heading from content to prevent
    duplication, and the indentation the lines below it share.

    Only the first line with text is the title. A '# PageName' line further
    down, or in a code block, is the caller's text and stays.

    Refuses content that was nothing but that heading (TitleHeadingOnly). The
    commands check for empty content before they get here, so text the
    removal empties had passed that check, and was written as an empty block,
    or as "Added 0 block(s)" with exit 0. Checked here, where the text is
    emptied, so every writer that removes the heading refuses it the same way.
    """
    lines = content.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    # From the line's start, as before: " # Title" stays text (see
    # test_the_title_is_stripped_once).
    title = re.compile(rf"#\s+{re.escape(page_name)}\s*", re.IGNORECASE)
    if first is not None and title.fullmatch(lines[first]):
        lines = lines[first + 1:]
    # The lines below go out together: stripped alone, the first lost its
    # indentation and became the parent of the lines that shared it.
    stripped = textwrap.dedent("\n".join(lines)).strip()
    if content.strip() and not stripped:
        raise TitleHeadingOnly(page_name)
    return stripped


_HEADING_SUFFIX_RE = re.compile(r'(\s*\{\{[^}]*\}\})+\s*$')


def normalize_heading(text: str) -> str:
    """Normalize a heading string for comparison.

    Uses only the first line: a heading block can carry trailing Logseq
    block-properties (``id::``, ``collapsed::``, ...) on the lines *after* the
    heading text, so the heading itself is line one. Then strips trailing renderer
    macros (e.g. ``{{renderer :todomaster}}``) and collapses whitespace, so
    equivalent headings compare equal regardless of decoration. Enables matching
    ``## Tasks`` against ``## Tasks {{renderer :todomaster}}`` or against
    ``## Focus Topics W24\nid:: fedcba98-...\ncollapsed:: true``.
    """
    if not text:
        return ""
    first_line = text.strip().split('\n', 1)[0]
    stripped = _HEADING_SUFFIX_RE.sub('', first_line)
    return ' '.join(stripped.split())



def refuse_split_heading(heading: str, *, command: str) -> None:
    """:func:`refuse_split_block` for the heading ``command`` writes a block
    under (--under-heading, or its default from the config or
    LOGSEQ_JOURNAL_HEADING). It is a block of its own, and may be written
    first, so it is checked before the command writes anything."""
    if heading:
        if not normalize_heading(heading):
            # find_headings matches nothing for an empty target, so every run
            # would create one more empty "heading" block.
            raise SplitBlockError(
                f"The heading {heading!r} has no text once spaces and macros are "
                "removed, so no block can match it and every run would create a "
                "new one. Nothing was written.\n"
                "  - name one heading          -> a single line, such as \"## Log\"",
                line=1, kind="empty_heading")
        refuse_split_block(heading, command=command, where="The heading",
                           ways="  - name one heading          -> a single line, "
                                "such as \"## Log\"")
        # Checked here too, not only in LogseqAPI: by the time the heading is
        # written, the page it goes on may have been created (#56).
        refuse_id_lines(heading, where="The heading")

@dataclass(frozen=True)
class HeadingMatch:
    """A block whose first line is the heading looked for."""
    uuid: str
    depth: int          # 0 = top of the page
    parent: str | None  # the parent's first line; None at the top
    block: dict         # the block with its children, for a section read

    @property
    def line(self) -> str:
        """The block's first line, normalized: how it is compared and shown."""
        return normalize_heading(self.block.get("content") or "")


def find_headings(blocks, heading: str) -> list:
    """Every block in ``blocks`` that matches ``heading``, in page order.

    A target that is a heading (``## Log``) matches at any depth: a page may
    keep its headings under a day's block, and a writer that compared the top
    only created a second heading at the end of the page (#159). A target
    that is no heading (``Notes``) matches at the top only, as the writers
    always did: a bullet deep in the tree is no place to write under. The
    rule runs on the normalized target, so leading space from a config file
    does not turn a heading into plain text. Only the first line is compared,
    never Logseq's heading property: without the property a heading would
    not be found and would be created again, silently.
    """
    target = normalize_heading(heading)
    if not target:
        return []
    return _walk(blocks, lambda line: line == target, deep=bool(HEADING_LINE.match(target)))


def _walk(blocks, matches, *, deep: bool) -> list:
    """The blocks whose first line ``matches``, in page order, below the top
    only when ``deep``."""
    found = []

    def walk(nodes, depth, parent):
        for block in nodes or []:
            if not isinstance(block, dict):
                continue
            content = block.get("content") or ""
            if matches(normalize_heading(content)):
                found.append(HeadingMatch(block.get("uuid"), depth, parent, block))
            if deep:
                walk(block.get("children"), depth + 1, content.split("\n", 1)[0])

    walk(blocks, 0, None)
    return found


def refuse_ambiguous_heading(page_name: str, heading: str, matches) -> NoReturn:
    """Refuse a write under ``heading`` that several blocks match.

    Taking the top one, or the first, would write into one of them by a rule
    the caller cannot see; with a duplicate left by #159, into the wrong one.
    Text from the graph goes out through repr(), so a control character in it
    shows instead of acting on the terminal.
    """
    lines = [f"Several headings match {heading!r} on {page_name!r}; refusing to guess."]
    for m in matches:
        where = "at top level" if m.depth == 0 else f"depth {m.depth}  under {m.parent!r}"
        lines.append(f"  {m.uuid}  {where}")
    lines.append("Make it unique: merge one into the other with move-block, or remove one "
                 "with remove-block (each needs its hash: get-block --id UUID --json). "
                 "To write one block under a given heading: insert-block --child-of UUID.")
    raise AmbiguousTarget("\n".join(lines), matches=[m.uuid for m in matches])


def refuse_heading_in_content(roots, heading: str | None) -> None:
    """Refuse content that holds ``heading`` itself, at any depth, when it is
    written under that heading. A plain target is exempt: it matches at the
    top of the page only, and the content goes below it."""
    target = normalize_heading(heading or "")
    if not HEADING_LINE.match(target):
        return
    if find_headings(roots, heading):
        raise HeadingInContent(
            f"The content holds the heading {heading!r} it is written under; written, "
            "it would be a second one on the page. Remove it from the content.",
            heading=heading)


def _read_matches(api, page_name, heading, cached):
    # The flag goes on only when it is off: stand-ins for the client that
    # predate it keep working for every caller that reads the cache.
    fresh = {} if cached else {"cached": False}
    blocks = api.get_page_blocks_tree(page_name, **fresh) or []
    return blocks, find_headings(blocks, heading)


def find_similar_headings(blocks, heading: str) -> list:
    """Headings at any depth with the text of ``heading`` at another level
    (``### X`` for ``## X``), in page order: a heading that is about to be
    created next to one of them is likely a wrong level, not a new heading.
    Empty for a target that is no heading, which has no level."""
    target = normalize_heading(heading)
    if not HEADING_LINE.match(target):
        return []
    text = HEADING_LINE.sub("", target)
    return _walk(blocks, lambda line: (line != target and bool(HEADING_LINE.match(line))
                                       and HEADING_LINE.sub("", line) == text), deep=True)


@dataclass(frozen=True)
class HeadingResult:
    """The heading a write goes under: found, or created by this write.
    ``similar`` are the headings with its text at another level, named when
    it was created (empty when it was found)."""
    uuid: str
    created: bool
    similar: tuple = ()


def similar_heading_note(similar) -> str:
    """The sentence that names the first of ``similar``."""
    first = similar[0]
    more = f" and {len(similar) - 1} more" if len(similar) > 1 else ""
    return (f"A heading with the same text exists at another level: {first.line!r} "
            f"({first.uuid}){more}")


def heading_fields(result: HeadingResult | None) -> dict:
    """The --json keys for the heading a write went under; none for a write
    at the top of the page."""
    if result is None:
        return {}
    return {"heading_created": result.created, **similar_heading_fields(result.similar)}


def similar_heading_fields(similar) -> dict:
    """``similar_heading`` in --json, the first of ``similar``; none without."""
    if not similar:
        return {}
    return {"similar_heading": {"uuid": similar[0].uuid, "content": similar[0].line}}


def lookup_heading(api, page_name: str, heading: str, *, cached: bool = True):
    """``(uuid or None, similar)`` from one read, for a preview: the heading's
    uuid, and when it is missing, the headings :func:`find_similar_headings`
    names. Several matches are refused, as by :func:`find_heading`."""
    blocks, matches = _read_matches(api, page_name, heading, cached)
    if len(matches) > 1:
        refuse_ambiguous_heading(page_name, heading, matches)
    if matches:
        return matches[0].uuid, ()
    return None, tuple(find_similar_headings(blocks, heading))


def find_heading(api, page_name: str, heading: str, *, cached: bool = True) -> str | None:
    """Find an existing heading block's UUID on a page; never create one.

    Split out of :func:`find_or_create_heading` for the --dry-run paths: a
    preview that creates the heading it only meant to report has already written
    to the graph, which is the one thing --dry-run promises not to do.

    Returns the UUID, or None if no block on the page matches the heading.
    Several matches are refused (AmbiguousTarget), for the preview as for
    the run.
    """
    _, matches = _read_matches(api, page_name, heading, cached)
    if len(matches) > 1:
        refuse_ambiguous_heading(page_name, heading, matches)
    return matches[0].uuid if matches else None


def find_upsert_target(api, page_name: str, under_heading: str, upsert_heading: str):
    """Which block ``--upsert-heading`` replaces: ``(heading_uuid, matches, similar)``.

    The one choice the live run and the preview share, so a preview cannot
    name another block than the run writes. It reads without the cache, since
    the answer decides which block is overwritten, and it never creates
    anything: it runs before the journal page and the heading are brought into
    existence. ``heading_uuid`` is None when the page has no such heading;
    ``matches`` are the uuids of the heading's children that match, every one
    of them, so that the caller can refuse more than one instead of taking the
    first. ``similar`` names, for a missing heading, the headings with its
    text at another level (:func:`find_similar_headings`), from the same read.
    """
    heading_uuid, similar = lookup_heading(api, page_name, under_heading, cached=False)
    if not heading_uuid:
        return None, [], similar
    heading_block = api.get_block(heading_uuid, include_children=True, cached=False)
    target = normalize_heading(upsert_heading)
    return heading_uuid, [child.get("uuid") for child in (heading_block or {}).get("children") or []
                          if isinstance(child, dict)
                          and normalize_heading(child.get("content", "")) == target], ()


def find_or_create_heading(api, page_name: str, heading: str, *,
                           keep_last: bool = False) -> HeadingResult:
    """Find heading block on page, create if missing, and say so.

    Matches existing headings tolerantly via :func:`normalize_heading` so that
    renderer macros and whitespace variations do not cause spurious duplicates,
    at any depth (:func:`find_headings`); several matches are refused.

    Returns a :class:`HeadingResult`. A heading that is created is reported
    on stderr, with the heading of the same text at another level if there
    is one: created silently, a typo or a wrong level once left a second
    heading nobody noticed (#159). The lookup, the refusal and the similar
    headings share one read. A heading Logseq does not create raises
    WriteNotVerified from the API; the callers once wrote to the top of the
    page instead, with a warning (removed once every write was proven).

    A heading that is missing is a write at the end of the page like any
    other, so with ``keep_last`` (``[graph] keep_empty_blocks_last``) it goes
    directly before the empty blocks that end the page (#110).
    """
    found, similar = lookup_heading(api, page_name, heading)
    if found:
        return HeadingResult(found, False)
    uuid = None
    if keep_last:
        uuids, _ = before_first_empty(api, [{"content": heading, "children": []}],
                                      page_name=page_name)
        if uuids:
            uuid = uuids[0]
    if uuid is None:
        uuid = api.append_block_in_page(page_name, heading)["uuid"]
    print_note(f"Created heading {heading!r} on {page_name!r}.")
    if similar:
        print_note(similar_heading_note(similar))
    return HeadingResult(uuid, True, similar)


def first_empty_under(api, nodes: list, page_name: str, heading: str | None):
    """The empty block a write of ``nodes`` under ``heading`` (or at the end of
    the page, with no heading) would go before, for a preview: it reads, and
    never creates the heading. With the heading missing there is none to name:
    the heading would go before the empty blocks at the end of the page, and a
    write reports where its content went, not that (#110)."""
    if not heading:
        return first_empty_at_end(api, nodes, page_name=page_name)
    found = find_heading(api, page_name, heading)
    return first_empty_at_end(api, nodes, parent_uuid=found) if found else None
