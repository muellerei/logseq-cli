import json
import sys

import click
import requests

from logseq_cli.api import rename_refused
from logseq_cli.blockprops import (
    REF_TARGET_ID_NOTE,
    apply_block_properties,
    check_property_pairs,
    parse_property_pairs,
)
from logseq_cli.blocktext import refuse_split_block, refuse_split_tree, with_hashes_in
from logseq_cli.cliinput import content_or_file
from logseq_cli.config import keep_empty_blocks_last, load_config
from logseq_cli.group import cli
from logseq_cli.headings import (
    READ_HEADING_HELP,
    UNDER_HEADING_HELP,
    heading_fields,
    refuse_split_heading,
    strip_title_heading,
)
from logseq_cli.ids import (
    BlockIdError,
    check_block_ids,
    require_text_besides_ids,
    tree_without_block_ids,
    without_block_ids_noted,
)
from logseq_cli.lookup import find_backlinks, incoming_block_refs, refs_refusal
from logseq_cli.notes import print_note
from logseq_cli.outlinetext import count_blocks, note_quote_breaks, parse_hierarchical_content
from logseq_cli.output import (
    ambiguous_message,
    fail,
    before_empty_fields,
    follow_page,
    follow_page_to_write,
    follow_pages,
    handle_connection_error,
    json_text,
    output,
    uuid_fields,
)
from logseq_cli.safety import WriteCommand
from logseq_cli.sectionwrite import apply_section_plan, plan_fields, plan_lines, plan_section_write
from logseq_cli.pagenames import (
    AmbiguousAliasError,
    js_trim,
    page_name_to_create,
    refuse_alias,
    resolve_page,
)
from logseq_cli.render import (
    blocks_to_markdown,
    blocks_with_ids,
    bound,
    count_unresolved_refs,
    extract_backlink_names,
    extract_page_links,
    extract_section,
    several_sections_note,
    first_uuids,
    hanging,
    is_properties_block,
    outline_blocks,
    process_blocks,
    resolve_refs_in_blocks,
)
from logseq_cli.strictinsert import (
    BEFORE_EMPTY_SUFFIX,
    create_missing_page,
)


@cli.command("get-all-pages", epilog="""\b
Example:
  logseq-cli --token TOKEN get-all-pages --json | head
""")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def get_all_pages(ctx, as_json):
    """List all pages in the graph."""
    api = ctx.obj["api"]
    pages = api.get_all_pages()

    if as_json:
        output(pages, True)
    else:
        for page in sorted(pages, key=lambda p: (p.get("name") or "").lower()):
            name = page.get("originalName") or page.get("name", "")
            click.echo(name)

def _extract_backlink_context(refs, limit: int) -> list:
    """Extract linking pages together with the blocks that do the linking.

    ``getPageLinkedReferences`` already answers ``[page, [block, ...]]`` pairs,
    so the blocks arrive with the same call that yields the names — no second
    read. ``extract_backlink_names`` keeps only the name; this keeps both.

    ``limit`` caps the blocks kept per page and the remainder is reported as
    ``withheld``, the same bargain the other reads make: a page mentioned fifty
    times must not decide the size of the output.
    """
    if not refs or not isinstance(refs, list):
        return []
    entries = []
    for entry in refs:
        if not (isinstance(entry, (list, tuple)) and len(entry) >= 1):
            continue
        page_info = entry[0]
        if not isinstance(page_info, dict):
            continue
        name = page_info.get("originalName") or page_info.get("name", "")
        if not name:
            continue
        raw_blocks = entry[1] if len(entry) > 1 and isinstance(entry[1], list) else []
        blocks = []
        for block in raw_blocks:
            if not isinstance(block, dict):
                continue
            content = (block.get("content") or "").strip()
            # A properties block is the linking page's own metadata; it holds no
            # mention and would read as context that is not there.
            if not content or is_properties_block(content):
                continue
            blocks.append({"uuid": block.get("uuid", ""), "content": content})
        kept = blocks[:limit] if limit else blocks
        item = {"page": name, "blocks": kept}
        # Counted against what was kept, not against ``limit``: the caller
        # supplies that number, and deriving the count from it is what let a
        # negative value report more withheld than the page ever held.
        if len(kept) < len(blocks):
            item["withheld"] = len(blocks) - len(kept)
        entries.append(item)
    return sorted(entries, key=lambda e: e["page"])

def named_twice(pairs):
    """The first page named twice, as ``(name, earlier name)``, else ``None``.

    ``pairs`` holds ``(name shown, name compared)`` for each page asked for.
    Logseq finds a page by its lower-cased name (JavaScript toLowerCase,
    measured on 0.10.15: 'ß' stays apart from 'ss', so casefold() would merge
    two pages). Never fails: the caller decides what a repeat means.
    """
    seen = {}
    for shown, key in pairs:
        if key.lower() in seen:
            return shown, seen[key.lower()]
        seen[key.lower()] = shown
    return None

@cli.command("get-page", epilog="""\b
Examples:
  logseq-cli --token TOKEN get-page --name "Project Alpha"
  logseq-cli --token TOKEN get-page --name "2026-05-08, friday" --resolve-refs --with-ids
  logseq-cli --token TOKEN get-page --name "Project Alpha" --heading "## Open Points"
  logseq-cli --token TOKEN get-page --name "Project Alpha" --outline
  logseq-cli --token TOKEN get-page --name "Project Alpha" --max-chars 20000
  logseq-cli --token TOKEN get-page --name A --name B    # batch read
Notes:
  --resolve-refs puts what Logseq shows of each ((uuid)) block-ref, and its page, in its place.
  --with-ids prefixes each line with the block UUID (replaces --json | jq).
  --heading returns only the matching heading-block + its children; with
  several matches, all sections, with a warning.
  --outline lists the headings with their UUIDs, the page's table of contents;
  with --heading, the outline of that section.
  --max-chars cuts the blocks so the output fits, in the format printed. The
  cut falls between blocks; pages past it are not printed. stderr names what
  was withheld and where; --json carries the same as "withheld" and "cut".
  --from-block continues a cut read: same command, plus the uuid the note
  names. The block's ancestors come along as context. A block that does not
  fit is named with the --max-chars it needs instead. Both flags refuse a
  page named twice, an alias and its page included.
  Without --max-chars, an output over 20000 characters is reported on stderr
  with the options that would narrow it; stdout is unchanged.
  An alias (from a page's alias::) reads the page it names; --json keeps the
  name given in "page" and adds "alias_of". An alias two pages claim is
  reported like a missing page, with the candidates.
""")
@click.option("--page", "--name", required=True, multiple=True, help="Page name (repeatable for batch: --name A --name B)")
@click.option("--no-backlinks", is_flag=True, help="Skip backlink computation")
@click.option("--resolve-refs", is_flag=True, help="Replace ((uuid)) block references with what Logseq shows, on one line: the target's first line (its body if it has none) and its page")
@click.option("--with-ids", "with_ids", is_flag=True, help="Prefix each block line with its UUID (format: <uuid>\\t<indent>\\t<content>)")
@click.option("--heading", default=None, help="Return only the section under this heading (e.g. '## Focus Topics W17'); fails when the page has no such heading. " + READ_HEADING_HELP)
@click.option("--outline", is_flag=True, help="Only the headings, one line each with its UUID, indented by how they nest: a heading inside another's section one tab deeper. A heading is what Logseq reads as one. No backlinks; not with --format markdown")
@click.option("--max-chars", "max_chars", type=int, default=None, help="Cut the blocks so the output fits in N characters, 1 or greater. The cut falls between blocks; what is withheld is reported on stderr and, with --json, as 'withheld'/'cut' fields. Page headers and backlinks are not cut")
@click.option("--from-block", "from_block", default=None, help="Start at this block, as named by a --max-chars note: pages and blocks before it are skipped, its ancestors kept as context")
@click.option("--format", "output_format", type=click.Choice(["text", "markdown"]), default="text", help="Output format: text (default) or markdown (Logseq-compatible)")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def get_page(ctx, page, no_backlinks, resolve_refs, with_ids, heading, outline, max_chars, from_block, output_format, as_json):
    """Get page content with backlinks. Pass --name multiple times for batch reads."""
    api = ctx.obj["api"]
    missing = []
    no_heading = []
    unread_backlinks = {}
    dead_refs = []

    # Before any read: a refused call should cost nothing and say why.
    if max_chars is not None and max_chars < 1:
        fail("--max-chars must be 1 or greater.", as_json)
    if outline and output_format == "markdown" and not as_json:
        # Markdown has nowhere to put the uuid, and the uuid is what an
        # outline is read for.
        fail("--outline prints UUIDs; it cannot be combined with --format markdown.", as_json)
    if max_chars is not None or from_block:
        # A cut read continues by block uuid, and a page read twice holds each
        # uuid twice: the continuation would jump back into the first copy.
        twice = named_twice((name, name) for name in page)
        if twice:
            fail(f"page '{twice[0]}' is named twice ('{twice[1]}'); "
                 f"--max-chars and --from-block need each page once.", as_json)

    # Each name as the page Logseq would open (#63). One claimed by two pages
    # is reported like a missing one, so the other names still read.
    refs, ambiguous = follow_pages(api, page, as_json)
    if max_chars is not None or from_block:
        # Again after resolving: an alias and its page are one page read twice.
        twice = named_twice((ref.requested, ref.page) for ref in refs if ref)
        if twice:
            fail(f"page '{twice[0]}' is named twice ('{twice[1]}' "
                 f"means the same page); --max-chars and --from-block need "
                 f"each page once.", as_json)

    def _fetch_one(name, ref):
        if ref is None:
            # No blocks key: an empty list would read as an empty page.
            return {"page": name, "ambiguous": ambiguous[name]}
        page_name = ref.page
        # A page that does not exist is an error, not an empty result: Logseq's
        # getPage returns null for it but a real object for an existing-but-empty
        # page. Without this check both render as "(empty page)" and the caller
        # cannot tell "typo in the name" from "nothing written yet".
        if api.get_page(page_name) is None:
            missing.append(name)
        blocks = api.get_page_blocks_tree(page_name)
        if as_json:
            # From the content as stored: before a cut keeps part of the tree
            # and before --resolve-refs rewrites the text.
            blocks = with_hashes_in(blocks)
        if no_backlinks or heading or outline:
            backlinks = []
        else:
            # The page itself was read; its backlinks are the extra. If they
            # cannot be read, the content is still printed and the call fails
            # after it, as get-backlinks does (#93).
            backlinks, error = _backlinks(api, page_name)
            if error:
                unread_backlinks[name] = error
        if heading and name not in missing:
            blocks = extract_section(blocks, heading) if blocks else []
            if len(blocks) > 1:
                print_note(several_sections_note(heading, name, len(blocks)))
            if not blocks:
                # Asked for one section and got none: that is not an empty
                # page. A warning and "(empty page)" with exit 0 read as done
                # (#93); it fails below, after the other pages are printed.
                no_heading.append(name)
        if outline and blocks:
            # Before resolving: refs in the blocks the outline drops would
            # cost a lookup each and never be printed.
            blocks = outline_blocks(blocks)
        if resolve_refs and blocks:
            resolve_refs_in_blocks(api, blocks, dead_refs)
        return {**ref.fields(), "blocks": blocks, "backlinks": backlinks}

    results = [_fetch_one(name, ref) for name, ref in zip(page, refs)]
    first_uuid = first_uuids(results)

    for result in results:
        if result["page"] in missing:
            result["exists"] = False
        if result["page"] in unread_backlinks:
            result["backlinks_error"] = unread_backlinks[result["page"]]

    def _dead_in(result):
        return [u for u in dead_refs
                if f"(({u}))" in json.dumps(result.get("blocks") or [])]

    def _render(results):
        if as_json:
            annotated = []
            for result in results:
                in_this = _dead_in(result)
                annotated.append({**result, "dead_refs": in_this} if in_this else result)
            # The shape follows what was asked for, not what survived a cut
            # or --from-block: several names answer with a list, always.
            payload = annotated if len(page) > 1 else annotated[0]
            return json_text(payload) + "\n"
        out = []
        for result in results:
            p, blocks, backlinks = result["page"], result.get("blocks"), result.get("backlinks")
            if p in missing:
                placeholder = "(page does not exist)"
            elif p in no_heading:
                placeholder = f"(no heading '{heading}')"
            elif p in ambiguous:
                placeholder = ("(an alias of more than one page: "
                               f"{', '.join(ambiguous[p])})")
            elif result.get("withheld"):
                placeholder = f"({result['withheld']} block(s) withheld by --max-chars)"
            elif outline:
                placeholder = "(no headings)"
            else:
                placeholder = "(empty page)"
            if outline or with_ids:
                out.append(f"=== {p} ===\n\n")
                body = blocks_with_ids(blocks, first_line=outline) if blocks else placeholder
                out.append(body + "\n")
            elif output_format == "markdown":
                starts = bool(blocks) and blocks[0].get("uuid") == first_uuid.get(p)
                out.append((blocks_to_markdown(blocks, page_start=starts)
                            if blocks else placeholder) + "\n")
            else:
                out.append(f"=== {p} ===\n\n")
                out.append((process_blocks(blocks) if blocks else placeholder) + "\n")
                if p in unread_backlinks:
                    out.append(f"\nBacklinks: could not be read ({unread_backlinks[p]})\n")
                elif backlinks:
                    out.append(f"\nBacklinks ({len(backlinks)}):\n")
                    for bl in backlinks:
                        out.append(f"  <- {bl}\n")
            if len(page) > 1:
                out.append("\n")
        return "".join(out)

    # The options the size note may name: those that still work in this call.
    twice = (named_twice((name, name) for name in page)
             or named_twice((ref.requested, ref.page) for ref in refs if ref))
    hints = tuple(h for h, ok in (
        ("--max-chars", not twice),
        # --heading and --outline act before --from-block and could drop its block.
        ("--heading", heading is None and from_block is None),
        ("--outline", from_block is None and not outline
         and (output_format != "markdown" or as_json)),
    ) if ok)

    try:
        results, note = bound(results, _render, max_chars, from_block, "page", hints)
    except LookupError as exc:
        fail(str(exc), as_json)
    if note:
        print_note(note)

    # The notices below speak about what is printed, so they come after the cap.
    if not resolve_refs:
        total_refs = sum(count_unresolved_refs(r.get("blocks") or []) for r in results)
        if total_refs > 0:
            print_note(
                f"⚠️  {total_refs} unresolved block-ref(s) in output — "
                f"re-run with --resolve-refs to inline them.",
            )
    elif dead_refs:
        # Only sayable with --resolve-refs: without it nothing is looked up, so
        # a raw ((uuid)) in the output means "not resolved", not "gone". With
        # it, the two look identical on stdout — this is what tells them apart.
        # A notice rather than an error: the page is still readable, and one
        # stale ref must not cost the whole read.
        for uuid in dead_refs:
            results_with = [r["page"] for r in results if uuid in _dead_in(r)]
            if not results_with:
                continue
            print_note(f"⚠️  block-ref (({uuid})) points at a block that no "
                       f"longer exists (on {', '.join(results_with)})")

    click.echo(_render(results), nl=False)

    # Exit non-zero if any requested page is absent. Batch reads still print every
    # page that does exist first, so one typo does not cost the whole result.
    # The payload already went to stdout; the error goes to stderr only.
    # One error object for both, so stderr stays one JSON document.
    if missing or ambiguous or no_heading or unread_backlinks:
        summary, lines, fields = [], [], {}
        if missing:
            summary.append("Page(s) not found")
            lines += [f"Page '{name}' not found" for name in missing]
            fields["missing"] = missing
        if ambiguous:
            summary.append(ambiguous_message(ambiguous))
            lines.append(ambiguous_message(ambiguous))
            fields["ambiguous"] = ambiguous
        if no_heading:
            summary.append(f"Heading '{heading}' not found in: {', '.join(no_heading)}")
            lines.append(summary[-1])
            fields["heading_not_found"] = no_heading
        if unread_backlinks:
            summary.append(f"Could not read the backlinks of: {', '.join(unread_backlinks)}")
            lines.append(summary[-1])
            fields["backlinks_unread"] = sorted(unread_backlinks)
        if as_json:
            fail(". ".join(summary), True, **fields)
        for line in lines:
            click.echo(f"Error: {line}", err=True)
        sys.exit(1)

@cli.command("search-pages", epilog="""\b
Example:
  logseq-cli --token TOKEN search-pages --query "Roadmap"
Note:
  Case-insensitive substring match on page names. For content search use find-block.
""")
@click.option("--query", required=True, help="Search query (case-insensitive)")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def search_pages(ctx, query, as_json):
    """Search pages by name (case-insensitive substring match)."""
    api = ctx.obj["api"]
    # Filtered here rather than in datalog, which is deliberate and was
    # measured: pulling all pages costs 187ms of Logseq's own time, the filter
    # below 0.38ms, and the transfer nothing worth naming over loopback.
    # Against that, a query would have to disjoin over :block/original-name and
    # :block/name AND normalise case itself (clojure.string/includes? is
    # case-sensitive) to match what the two lines below do for free - and it
    # would interpolate a user value into datalog, a class of bug this codebase
    # has already paid for once. get_all_pages() is cached and wanted by a
    # dozen other commands anyway. find-block queries datalog because block
    # content is orders of magnitude more data; page names are not.
    pages = api.get_all_pages()
    query_lower = query.lower()
    matches = [
        p for p in pages
        if query_lower in (p.get("name") or "").lower()
        or query_lower in (p.get("originalName") or "").lower()
    ]

    if as_json:
        output(matches, True)
    else:
        if not matches:
            click.echo("No pages found.")
        else:
            click.echo(f"Found {len(matches)} page(s):")
            for p in sorted(matches, key=lambda x: (x.get("name") or "").lower()):
                click.echo(f"  {p.get('originalName') or p.get('name', '')}")

def _backlinks(api, page_name, extract=extract_backlink_names, note=None):
    """Logseq's backlink request, and a scan of every page when it fails.

    Returns ``(backlinks, error)``. If the scan fails as well, ``error`` names
    why and ``backlinks`` is empty; that empty list used to be the answer,
    "no backlinks" with exit 0 for a page never read (#93). The callers print
    what they have and fail after it, naming the page. A timeout is not
    caught: Logseq is hanging, and the next page would wait just as long.
    """
    try:
        refs = api.get_page_linked_references(page_name)
        return (extract(refs) if refs else []), None
    except requests.Timeout:
        raise
    except Exception as e:
        if note:
            note(f"Warning: Native backlinks request failed ({e}), trying brute-force...")
        try:
            return find_backlinks(api, page_name), None
        except requests.Timeout:
            raise
        except Exception as scan_error:
            return [], f"{type(scan_error).__name__}: {scan_error}"


@cli.command("get-backlinks", epilog="""\b
Examples:
  logseq-cli --token TOKEN get-backlinks --name "Alice"
  logseq-cli --token TOKEN get-backlinks --name "Alice" --name "Bob"    # batch
""")
@click.option("--page", "--name", required=True, multiple=True, help="Page name to find backlinks for (repeatable for batch: --name A --name B)")
@click.option("--with-context", is_flag=True, help="Also show the blocks that do the linking, not just the page names. They come with the same API call, so this costs no extra read")
@click.option("--limit", type=int, default=3, show_default=True, help="With --with-context: blocks kept per linking page; the remainder is reported as withheld. 0 keeps all, negative is rejected")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def get_backlinks(ctx, page, with_context, limit, as_json):
    """Find pages that link to the given page(s) (uses native Logseq API). Pass --name multiple times for batch."""
    api = ctx.obj["api"]

    if limit < 0:
        fail("--limit must be 0 or greater (0 keeps all).", as_json)

    unreadable = {}

    def _extract(refs):
        if with_context:
            return _extract_backlink_context(refs, limit)
        return extract_backlink_names(refs)

    def _fetch_one(ref):
        backlinks, error = _backlinks(api, ref.page, _extract, note=print_note)
        if error:
            # Keyed by the name asked for, which is what results carry.
            unreadable[ref.requested] = error
        return backlinks

    # Logseq merges an alias group's references, but asked for the alias it
    # also lists the page itself, by its alias:: line (measured); asked for
    # the page, it does not. An alias two pages claim is reported per name,
    # as get-page does, so the other names still answer.
    refs, ambiguous = follow_pages(api, page, as_json)
    results = [{"page": name, "ambiguous": ambiguous[name]} if ref is None else
               {**ref.fields(), "backlinks": (bl := _fetch_one(ref)), "count": len(bl)}
               for name, ref in zip(page, refs)]
    for result in results:
        if result["page"] in unreadable:
            result["backlinks_error"] = unreadable[result["page"]]

    if as_json:
        output(results if len(results) > 1 else results[0], True)
    else:
        for result in results:
            p, backlinks = result["page"], result.get("backlinks")
            if p in ambiguous:
                click.echo(f"'{p}': an alias of more than one page: "
                           f"{', '.join(ambiguous[p])}")
            elif p in unreadable:
                click.echo(f"!! could not read the backlinks of '{p}': {unreadable[p]}")
            elif not backlinks:
                click.echo(f"No backlinks found for '{p}'.")
            else:
                click.echo(f"Backlinks to '{p}' ({len(backlinks)}):")
                for bl in backlinks:
                    if isinstance(bl, dict):
                        click.echo(f"  <- {bl['page']}")
                        for block in bl["blocks"]:
                            click.echo(hanging(block["content"], "       ", deeper=2))
                        if bl.get("withheld"):
                            click.echo(f"       ... {bl['withheld']} more not shown")
                    else:
                        click.echo(f"  <- {bl}")
            if len(results) > 1:
                click.echo()
    # One failure for both causes, so neither message is lost behind the other.
    if unreadable or ambiguous:
        messages, fields = [], {}
        if unreadable:
            messages.append(f"Could not read the backlinks of {len(unreadable)} page(s): "
                            f"{', '.join(unreadable)}.")
            fields.update(reason="partial_read", backlinks_unread=sorted(unreadable))
        if ambiguous:
            messages.append(ambiguous_message(ambiguous))
            fields["ambiguous"] = ambiguous
        fail(" ".join(messages), as_json, **fields)

@cli.command("create-page", cls=WriteCommand, epilog="""\b
Example:
  logseq-cli --token TOKEN create-page --name "Alice Example"
Note:
  For pages with properties, use create-page (no --content) + multiple set-property,
  THEN add-note-content for the body. Properties via --content land as bullet-blocks
  (NOT as real properties).
  --content is ONE block: a "- " or "# " line after the first, or a code fence
  nothing closes, is refused, since Logseq would read it as a block of its own.
  A quote ends at a blank line, and the paragraph after it shows as plain
  text: written anyway, with a Note on stderr. Start the blank line with ">"
  to keep the paragraph in the quote.
  An id:: line in --content is dropped with a Note: Logseq would make it the
  block's uuid. insert-block --keep-ids writes a block under a given uuid.
""" + REF_TARGET_ID_NOTE)
@click.option("--page", "--name", required=True, help="Page name")
@click.option("--content", default=None, help="Initial content for the page")
@click.option("--dry-run", is_flag=True, help="Report whether the page exists and what would be created, without writing")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def create_page(ctx, page, content, as_json, dry_run):
    """Create a new page, optionally with initial content."""
    api = ctx.obj["api"]

    # The name Logseq creates the page under: [[X]] makes X, a journal title
    # in another format the journal under the graph's name (measured, 0.10.15).
    # The same name serves the check below, the preview, the write,
    # --content and the output; createPage alone is sent the name as asked.
    asked, page = page, page_name_to_create(api, page)

    # Logseq answers createPage for an existing page with that page, so the
    # call alone cannot tell "created" from "was already there" — the command
    # reported success either way, and --content went on to append to the page
    # that existed. A retry after a timeout therefore duplicated content and
    # was told the write had succeeded. Ask first.
    exists = api.get_page(page) is not None
    # An alias already means a page: the refusal and the preview name it
    # (#63). The preview reports rather than refuses, an ambiguous one too.
    ref, candidates = None, None
    if exists:
        try:
            ref = resolve_page(api, page)
        except AmbiguousAliasError as e:
            if not dry_run:
                raise
            candidates = e.candidates
    id_note = None
    if content:
        # Written as one block, so it must come back as one (#47).
        refuse_split_block(content, command="create-page")
        # An id:: line would become the new block's uuid (#56). There is no
        # --keep-ids here: restoring an id is insert-block's, with its checks.
        # Text that was nothing but the id leaves nothing to write.
        (content,), id_note = without_block_ids_noted([content])
        if id_note:
            require_text_besides_ids(content)

    # Only for a write that would happen: a live run on a page that exists is
    # refused below, and the note would speak of text it never writes; a
    # preview of that run says it would not write.
    if id_note and not exists:
        print_note(id_note)
    if content and not exists:
        note_quote_breaks([{"content": content}])
    if dry_run:
        # The preview reports the state the live run would refuse on, rather
        # than refusing here: a preview that exits non-zero is indistinguishable
        # from one that failed to run.
        if as_json:
            output({**(ref.fields() if ref else {"page": page}),
                    **({"ambiguous": candidates} if candidates else {}),
                    "exists": exists, "would_create": not exists,
                    "has_content": content is not None, "dry_run": True}, True)
        elif exists:
            click.echo(f"[DRY RUN] Page '{page}' already exists — would not be created")
        else:
            click.echo(f"[DRY RUN] Would create page: {page}")
            if content:
                click.echo(f"  content: {content[:60]}{'...' if len(content) > 60 else ''}")
        return

    if ref is not None and ref.redirected:
        fail(f"'{page}' is an alias of '{ref.page}', so it names that page. Use "
             "add-note-content to add to it.", as_json=as_json, exists=True,
             **ref.fields())
    if exists:
        fail(f"Page '{page}' already exists. Use add-note-content to add to it, "
             "or delete-page first.", as_json=as_json, reason="page_exists",
             page=page, exists=True)

    # Logseq tells a journal by its name (measured). Without text, the first block
    # stays: a page with neither gets no file and is lost on a re-index.
    result = api.create_page(asked, first_block=content is None)

    if content:
        # Proven by the API: unchecked, this appended to a page that
        # create_page may have failed to create, and both failures stayed
        # invisible behind "Created page: ...".
        api.append_block_in_page(page, content)

    if as_json:
        output({"created": page, "page": result, "has_content": content is not None}, True)
    else:
        click.echo(f"Created page: {page}")
        if content:
            click.echo(f"Added content: {content[:60]}{'...' if len(content) > 60 else ''}")

@cli.command("add-note-content", cls=WriteCommand, reads_content_as_outline=True, epilog="""\b
Examples:
  logseq-cli --token TOKEN add-note-content --page "Alice" --content "Body text"
  logseq-cli --token TOKEN add-note-content --page "Project Alpha" \\
    --under-heading "## Roadmap" --content "Phase 2 - Kickoff"
Note:
  Counterpart of add-journal-block --under-heading for non-journal pages.
  The heading is found at any depth, created if missing (with a note), and
  refused when several headings match.
  id:: lines are dropped unless --keep-ids is given, and the command says so;
  text that is nothing but id:: lines is refused.
  An id:: line inside a code block (``` or ~~~) is code and is written as is.
  A code block stays one block: from a ``` or ~~~ line to the next such line
  without a bullet, every line is code. Without a bullet the fence goes on
  the block above; on a bullet line it is a block of its own. A fence
  nothing closes is refused: Logseq would let it swallow the blocks after it.
  --keep-ids restores an id only a ((ref)) still holds; it refuses, before
  writing anything, an id a block or page still has, one repeated in the
  content, and a second id:: line in one block.
  --content-file FILE is --content read from a file ('-' reads stdin), with
  the same rules; no shell quoting stands between the text and the command.
  [graph] keep_empty_blocks_last (or LOGSEQ_CLI_KEEP_EMPTY_BLOCKS_LAST): a write that ends
  a section goes before the empty blocks that end it, so they stay last, and
  nothing is overwritten.
""" + REF_TARGET_ID_NOTE)
@click.option("--page", "--name", required=True, help="Page name")
@click.option("--content", default=None, help="Content to add; this or --content-file is required")
@click.option("--content-file", "content_file", default=None, help="Read --content from this file instead ('-' reads stdin), so apostrophes, quotes and umlauts need no shell quoting. Mutually exclusive with --content")
@click.option("--create/--no-create", default=True, help="Create page if it doesn't exist")
@click.option("--under-heading", default=None, help="Insert content under this heading. " + UNDER_HEADING_HELP)
@click.option("--property", "properties", multiple=True, help="Set KEY=VALUE property on the created (root) block; repeatable. KEY follows set-property's rule: lower-cased, '_' read as '-', refused if Logseq would drop it")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show target page, heading and block count, without writing")
@click.option("--keep-ids", "keep_ids", is_flag=True, help="Keep the id:: values in the content instead of letting Logseq mint new ones, for moving or restoring an outline; an id only a ((ref)) still holds is restored, so the ref resolves again. Refused before any write: an id a block or page still has, a repeated or malformed one, two in one block")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def add_note_content(ctx, page, content, content_file, create, under_heading, properties, dry_run, keep_ids, as_json):
    """Add content to any page."""
    api = ctx.obj["api"]
    content = content_or_file(content, content_file)

    # Validate property pairs up-front so a bad pair fails before any write.
    try:
        check_property_pairs(properties)
    except ValueError as e:
        fail(str(e), as_json=as_json)
    refuse_split_heading(under_heading, command="add-note-content")
    keep_on = keep_empty_blocks_last(load_config())

    # Check if page exists. Not caught: Logseq answers null for a page that
    # does not exist, so an exception is a failed read, and taking it for
    # absence would create a page that may be there (#93). A missing page is
    # written under the name Logseq creates it with: a journal title in
    # another format is the journal, which may exist.
    ref, target = follow_page_to_write(api, page, as_json)
    page, existing = target.name, target.page

    if not existing and not create:
        fail(f"Page '{page}' not found. Use --create to create it.",
             as_json=as_json, page=page, created=False)

    content = strip_title_heading(content, page)

    # Checked before the dry run returns: a refused id is part of the preview.
    # The tree checked is the tree written; parsing the text again after
    # removing lines from it is how an announced id line once stayed in.
    tree = parse_hierarchical_content(content)
    refuse_split_tree(tree, command="add-note-content")
    try:
        note = check_block_ids(api, tree, keep_ids)
    except BlockIdError as e:
        fail(str(e), as_json=as_json, **{e.field: e.ids})
    if note:
        print_note(note)
        tree = tree_without_block_ids(tree)

    # "page" in the JSON is the name asked for (ref.fields), and this names
    # the page written, which differs for a name Logseq creates otherwise;
    # the run and its preview say it alike, in the text and in the JSON.
    where = f"under '{under_heading}' on '{page}'" if under_heading else f"'{page}'"

    plan = plan_section_write(api, page, under_heading, [("tree", tree)],
                              page_exists=existing is not None, keep_last=keep_on,
                              preview=dry_run)

    if dry_run:
        # Everything after this writes: the page, possibly the heading, then
        # the blocks. The block count comes from the same parse the live path
        # uses, so the preview reports what would land, not the line count.
        parsed_properties = dict(parse_property_pairs(properties))
        if as_json:
            output({**ref.fields(), "blocks_added": plan.blocks, "under_heading": under_heading,
                    "properties": parsed_properties, "position": where,
                    **plan_fields(plan), "dry_run": True}, True)
        else:
            click.echo(f"[DRY RUN] Would add {plan.blocks} block(s) to {where}")
            for line in plan_lines(plan):
                click.echo(line)
            for key, value in parsed_properties.items():
                click.echo(f"  {key}:: {value}")
        return

    written = apply_section_plan(api, plan, keep_ids=keep_ids,
                                 create_page=lambda: create_missing_page(api, target))
    uuids, ahead_of = written.uuids, written.anchor

    # The tree is not empty (text only of the title heading or of id:: lines
    # is refused above), and every insert is proven, so there is a first block.
    n = len(uuids)
    root_uuid = uuids[0]
    applied = apply_block_properties(api, root_uuid, properties) if properties else {}

    if as_json:
        output({
            **ref.fields(),
            "created": existing is None,
            "blocks_added": n,
            "content_added": True,
            "under_heading": under_heading,
            **uuid_fields(uuids),
            "properties": applied,
            "position": where,
            **before_empty_fields(ahead_of),
            **heading_fields(written.heading),
        }, True)
    else:
        if existing is None:
            click.echo(f"Created page: {page}")
        click.echo(f"Added {n} block(s) to {where}{BEFORE_EMPTY_SUFFIX if ahead_of else ''}")
        click.echo(f"  uuid: {root_uuid}")
        for key, value in applied.items():
            click.echo(f"  {key}:: {value}")

@cli.command("rename-page", cls=WriteCommand, epilog="""\b
Example:
  logseq-cli --token TOKEN rename-page --name "Old Name" --new-name "New Name"
Note:
  Updates all [[Old Name]] references in the graph automatically.
  An alias of a page is refused, naming the page: rename by its own name.
""")
@click.option("--page", "--name", required=True, help="Current page name")
@click.option("--new-name", required=True, help="New page name")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show the rename and the referencing pages, without writing")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def rename_page(ctx, page, new_name, dry_run, as_json):
    """Rename a page (updates all references across the graph)."""
    api = ctx.obj["api"]

    # Verify page exists first
    page_data = api.get_page(page)
    if not page_data:
        fail(f"Page '{page}' not found", as_json=as_json, page=page)
    refuse_alias(resolve_page(api, page), "rename-page")
    # What the page is called afterwards: the name goes to Logseq trimmed
    # (LogseqAPI.rename_page). A refusal quotes the name as given instead.
    sent = js_trim(new_name)

    if dry_run:
        # The run refuses in LogseqAPI.rename_page; the same check, so the
        # preview does not promise a rename that would merge or do nothing.
        why = api.rename_refusal(page, new_name)
        if why:
            raise rename_refused(page, new_name, why)
        # A rename reaches past the page itself: Logseq rewrites every [[Old]]
        # in the graph. The blast radius is the point of the preview, so it is
        # worth the extra read here — the write path never needs it. Backlinks
        # are best-effort: if the call fails the rename is still previewed, with
        # the reference count reported as unknown rather than as zero.
        referencing = None
        try:
            refs = api.get_page_linked_references(page)
            referencing = extract_backlink_names(refs) if refs else []
        except Exception as e:
            print_note(f"Warning: could not read backlinks ({e}); "
                       f"reference count unknown")

        payload = {"old_name": page, "new_name": sent, "dry_run": True}
        if referencing is None:
            payload["referencing_pages"] = None
            payload["referencing_page_count"] = None
        else:
            payload["referencing_pages"] = referencing
            payload["referencing_page_count"] = len(referencing)

        if as_json:
            output(payload, True)
        else:
            click.echo("[DRY RUN] Would rename page")
            click.echo(f"  from: {page}")
            click.echo(f"  to:   {sent}")
            if referencing is None:
                click.echo("  pages with references that would be rewritten: unknown")
            else:
                click.echo(f"  pages with references that would be rewritten: {len(referencing)}")
                for name in referencing[:10]:
                    click.echo(f"    <- {name}")
                if len(referencing) > 10:
                    click.echo(f"    ... and {len(referencing) - 10} more")
        return

    api.rename_page(page, new_name)

    result = {"old_name": page, "new_name": sent, "status": "renamed"}
    if as_json:
        output(result, True)
    else:
        click.echo(f"Renamed '{page}' -> '{sent}'")

@cli.command("delete-page", cls=WriteCommand, epilog="""\b
Examples:
  logseq-cli --token TOKEN delete-page --name "Obsolete Page" --dry-run
  logseq-cli --token TOKEN delete-page --name "Obsolete Page" --force
Note:
  Destructive. Interactively (TTY) it prompts; non-interactively it REQUIRES
  --force and fails otherwise — --json alone is not a confirmation.
  Refuses while ((block-refs)) from other pages point into it, and lists
  them; --force does not override that, --ignore-refs does.
  An alias of a page is refused, naming the page: delete by its own name.
""")
@click.option("--page", "--name", required=True, help="Page name to delete")
@click.option("--force", is_flag=True, help="Skip confirmation prompt (required when non-interactive)")
@click.option("--ignore-refs", is_flag=True, help="Delete even though ((block-refs)) from other pages point into it")
@click.option("--dry-run", is_flag=True, help="Show what would be deleted, without deleting")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def delete_page(ctx, page, force, ignore_refs, dry_run, as_json):
    """Delete a page from the graph."""
    api = ctx.obj["api"]

    # Verify page exists first
    page_data = api.get_page(page)
    if not page_data:
        fail(f"Page '{page}' not found", as_json=as_json, page=page)

    # The block count is what the user decides on, so a failed read must not
    # become a "0". That is the one value that makes a full page look safe to
    # drop, and it feeds the confirmation prompt as well as the preview.
    try:
        blocks = api.get_page_blocks_tree(page) or []
        block_count = count_blocks(blocks)
    except Exception as exc:
        block_count = None
        read_error = exc

    if block_count is None and (dry_run or not force):
        # Both paths exist to let someone decide. Without the count there is
        # nothing to decide on, so they stop instead of showing a number that
        # was never measured. --force is deliberately exempt below: there the
        # count is output, not a gate.
        fail(f"Cannot read the blocks of page '{page}' to report what would be "
             f"deleted ({read_error}). The page was left untouched.",
             as_json=as_json, page=page)
    if block_count is not None:
        # An empty page is where an alias shows; the read above is cached.
        # Unreadable under --force, it goes as named, as before #63.
        refuse_alias(resolve_page(api, page), "delete-page")

    # Asked by page, not by the uuids read above: that read may have failed,
    # and --force proceeds without it. By the name Logseq resolved, not the
    # one typed; see incoming_block_refs.
    refs = incoming_block_refs(api, page=page_data.get("name") or page)
    if refs and not ignore_refs:
        fail(refs_refusal(refs, f"page '{page}' from other pages"),
             as_json=as_json, page=page, refs=refs)

    if dry_run:
        if as_json:
            output({"page": page, "blocks": block_count, "refs_broken": len(refs),
                    "dry_run": True}, True)
        else:
            click.echo(f"[DRY RUN] Would delete page '{page}' ({block_count} block(s))")
            if refs:
                click.echo(f"  incoming block refs that would dangle: {len(refs)}")
        return

    # Confirmation gate. Prompt only when stdin is an interactive terminal;
    # otherwise --force is mandatory. The output format (--json) must never
    # double as a confirmation: a script may request JSON purely to parse data.
    if not force:
        if sys.stdin.isatty():
            if not click.confirm(f"Delete page '{page}' ({block_count} block(s))?"):
                # Declined: nothing was deleted, so the call did not do what it
                # says. "Aborted." with exit 0 read as done (#93).
                fail(f"Declined: page '{page}' was not deleted.", as_json=as_json,
                     reason="declined", page=page)
        else:
            fail(
                f"Refusing to delete page '{page}' non-interactively without --force. "
                f"Re-run with --force to confirm, or --dry-run to preview.",
                as_json=as_json, page=page, blocks=block_count,
            )

    api.delete_page(page)

    # Only --force reaches this with an unknown count (see the guard above).
    # "unknown" is the honest word for it: the delete happened, the size did
    # not get measured, and reporting 0 would misdescribe what was removed.
    result = {"page": page, "status": "deleted", "blocks": block_count,
              "refs_broken": len(refs)}
    if as_json:
        output(result, True)
    else:
        size = "unknown" if block_count is None else f"{block_count} block(s)"
        click.echo(f"Deleted page '{page}' ({size})")
        if refs:
            click.echo(f"  {len(refs)} incoming block ref(s) now point at nothing")

@cli.command("get-page-stats", epilog="""\b
Example:
  logseq-cli --token TOKEN get-page-stats --name "Alice"
Note:
  Shows blocks, words, inbound/outbound link counts.
""")
@click.option("--page", "--name", required=True, help="Page name")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
@click.pass_context
@handle_connection_error
def get_page_stats(ctx, page, as_json):
    """Show statistics for a page (blocks, words, links)."""
    api = ctx.obj["api"]
    ref = follow_page(api, page, as_json)
    page = ref.page
    blocks = api.get_page_blocks_tree(page)
    if blocks is None:
        fail(f"Page '{page}' not found.", as_json=as_json, page=page)

    def _collect(tree):
        total_blocks = 0
        total_words = 0
        outbound = set()
        all_text = []
        for block in tree:
            total_blocks += 1
            content = block.get("content", "")
            all_text.append(content)
            words = len(content.split()) if content.strip() else 0
            total_words += words
            outbound.update(extract_page_links(content))
            children = block.get("children", [])
            if children:
                cb, cw, co, ct = _collect(children)
                total_blocks += cb
                total_words += cw
                outbound.update(co)
                all_text.extend(ct)
        return total_blocks, total_words, outbound, all_text

    block_count, word_count, outbound_links, _ = _collect(blocks)

    # Inbound links as get-page reads them. A count is the whole answer here,
    # so a failure to read them fails the call; it used to become
    # inbound_count 0 with exit 0, also on a dropped connection (#93).
    inbound, error = _backlinks(api, page)
    if error:
        fail(f"Could not read the backlinks of '{page}': {error}", as_json,
             reason="partial_read", backlinks_unread=[page])

    stats = {
        **ref.fields(),
        "blocks": block_count,
        "words": word_count,
        "outbound_links": sorted(outbound_links),
        "outbound_count": len(outbound_links),
        "inbound_links": inbound,
        "inbound_count": len(inbound),
    }

    if as_json:
        output(stats, True)
    else:
        click.echo(f"=== {page} ===\n")
        click.echo(f"  Blocks:         {block_count}")
        click.echo(f"  Words:          {word_count}")
        click.echo(f"  Outbound links: {len(outbound_links)}")
        click.echo(f"  Inbound links:  {len(inbound)}")
        if outbound_links:
            click.echo(f"\n  Outbound: {', '.join(sorted(outbound_links))}")
        if inbound:
            click.echo(f"\n  Inbound:  {', '.join(inbound)}")
