"""What the command line may hand a command, and a write's text from it.

Every command parses through :class:`StrictCommand`, and the group through
:class:`StrictGroup`: an option that takes one value may be given once, and a
flag one way. The commands that take a block's text (--content,
--content-file, --tree) share the readers below, so that wherever they are
used an empty ``--content``, an unreadable file or malformed tree JSON is
refused the same way, with ``click.BadParameter`` and before any write. Nothing here talks to
Logseq, so all of it is tested without a mock; the layering tests keep it that
way (ADR 0003).
"""

import sys
import json
from collections import Counter
from pathlib import Path

import click

from logseq_cli.outlinetext import parse_hierarchical_content


def _normalize_json_tree(nodes) -> list:
    """Coerce a JSON-loaded tree into the shape ``parse_hierarchical_content`` produces.

    Each node must have a ``content`` string; ``children`` defaults to an empty list.
    """
    if not isinstance(nodes, list):
        raise click.BadParameter("Tree JSON must be an array of node objects.")
    out = []
    for node in nodes:
        if not isinstance(node, dict) or "content" not in node:
            raise click.BadParameter(
                "Tree JSON node must be an object with a 'content' field."
            )
        children = node.get("children") or []
        out.append({
            "content": str(node["content"]),
            "children": _normalize_json_tree(children),
        })
    return out


def parse_tree_input(raw: str) -> list:
    """Parse tree input from either JSON or tab-indented text.

    Auto-detection: first non-whitespace character ``[`` or ``{`` is treated as
    JSON, otherwise the input is fed through :func:`parse_hierarchical_content`.
    Returns a list of ``{"content": str, "children": [...]}`` nodes.
    """
    if raw is None:
        return []
    stripped = raw.lstrip()
    if not stripped:
        return []
    if stripped[0] in "[{":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as e:
            raise click.BadParameter(f"Invalid JSON tree: {e}")
        if isinstance(data, dict):
            data = [data]
        return _normalize_json_tree(data)
    return parse_hierarchical_content(raw)


def require_content(content: str, option: str = "--content") -> str:
    """Reject content that is empty or only whitespace, before any write.

    The mirror of the guard in :func:`read_content_file`, for text arriving on
    the command line. ``--content "$(cat missing.md)"`` collapses to an empty
    string when the substitution fails, and the shell reports that on stderr
    while still exiting 0 -- so without this check the CLI writes an empty
    block and reports success. A block with no content is never the intent,
    which is why this is an error rather than a warning.

    Returns the content unchanged, so callers can wrap the value in place.
    """
    if not content.strip():
        raise click.BadParameter(f"{option} is empty")
    return content


def read_content_file(path: str, option: str = "--content-file") -> str:
    """Read block content from a file, for ``--content-file``.

    The file is read as UTF-8 and returned as written (minus a trailing
    newline), so tab-indented hierarchies and flush top-level bullets survive
    unchanged. Unlike ``--content``, no shell quoting sits between the text and
    the CLI, which is why this is the safe path for content with apostrophes,
    quotes or umlauts. Two things are not text and go: a BOM, and the ``\\r``
    of a CRLF or CR line ending.

    ``-`` reads stdin instead, the convention every Unix tool shares: content
    that is already in a pipe would otherwise need a temporary file, which is
    the one detour this option exists to remove. A file literally named ``-``
    is then unreachable — the convention wins, and ``./-`` still names the file.
    stdin is read as bytes and decoded here, like the file: ``sys.stdin``
    decodes by the locale and keeps ``\\r``, so under ``LC_ALL=C`` invalid
    bytes went on as lone surrogates, and a pipe wrote what the same file
    did not.

    Raises :class:`click.BadParameter` for a missing, unreadable, non-UTF-8 or
    effectively empty file, so the caller fails before any write. ``option``
    is the flag the message names: ``insert-block --tree-file`` reads through
    here too.
    """
    if path == "-":
        where = "stdin"
        data = sys.stdin.buffer.read()
    else:
        where = path
        try:
            data = Path(path).read_bytes()
        except FileNotFoundError:
            raise click.BadParameter(f"{option} not found: {path}")
        except IsADirectoryError:
            raise click.BadParameter(f"{option} is a directory: {path}")
        except OSError as e:
            raise click.BadParameter(f"{option} cannot be read: {path} ({e})")
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise click.BadParameter(f"{option} is not valid UTF-8: {where} ({e})")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        raise click.BadParameter(f"{option} is empty: {where}")
    return raw.rstrip("\n")


def content_or_file(content, content_file, *, required=True):
    """The text of ``--content`` or of ``--content-file``, whichever was given.

    One place for the either/or, so the commands that use it answer both,
    neither and a bad file the same way. ``insert-block`` passes
    ``required=False``: ``--tree`` is its other source, and it words "neither"
    itself. The file's text is
    returned as if it had been passed as ``--content``: what the command does
    with it is unchanged. ``add-journal-block`` does not use this, since its
    ``--content-file`` means a tree, not ``--content``.
    """
    if content_file is None:
        if content is None and required:
            raise click.UsageError("Missing option '--content' (or '--content-file').")
        return content
    if content is not None:
        raise click.UsageError("Specify either --content or --content-file, not both.")
    return read_content_file(content_file)


class StrictCommand(click.Command):
    """A command whose single-value options may be given once.

    click keeps the last of two values without a word (8.5, measured):
    ``insert-block --content A --content B`` wrote B alone and exited 0.
    :func:`refuse_repeated_options` turns that into a usage error before the
    command runs. The group hands this class to every ``@cli.command``;
    ``WriteCommand`` inherits it, since a ``cls=`` would otherwise go around it.

    ``reads_content_as_outline`` marks a command that reads ``--content`` as an
    outline of blocks, so the refusal of a second ``--content`` can say how
    several blocks go into one call. A test holds the mark against the commands
    that call ``parse_hierarchical_content``.
    """

    def __init__(self, *args, reads_content_as_outline=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads_content_as_outline = reads_content_as_outline

    def parse_args(self, ctx, args):
        refuse_repeated_options(self, ctx, args)
        return super().parse_args(ctx, args)


class StrictGroup(click.Group):
    """The group: its own options checked like a command's, and every
    command registered on it a :class:`StrictCommand`."""

    command_class = StrictCommand

    def parse_args(self, ctx, args):
        refuse_repeated_options(self, ctx, args)
        return super().parse_args(ctx, args)


def refuse_repeated_options(command, ctx, args):
    """Raise ``click.UsageError`` when ``args`` give a single-value option twice.

    Refused: an option that takes a value, given more than once under any of
    its names, the same value or not; and a flag given both ways
    (``--create --no-create``). Allowed: the same flag twice in one direction,
    which loses nothing and is what a wrapper appending ``"$@"`` produces;
    options with ``multiple`` or ``count``. Only the command line counts, not
    the environment or a default.

    The count comes from click's own parser, so a value that looks like an
    option is a value. A parse error in this first pass (an unknown option, a
    missing value) is the one click raises in its own pass, with the same
    message. ``--help`` and ``--version`` are eager and come out of that pass
    mid-list: when one was given, nothing is checked, so they go first. Shell
    completion parses resiliently and is left alone.
    """
    if ctx.resilient_parsing:
        return
    _opts, rest, order = command.make_parser(ctx).parse_args(args=list(args))
    if any(p.is_eager for p in order):
        return
    counts = Counter(p for p in order
                     if isinstance(p, click.Option) and not p.multiple and not p.count)
    # A group's parser stops at the command's name: what follows is the
    # command's, and an option of the same name there is not the group's.
    seen = list(args)[:len(args) - len(rest)] if isinstance(command, click.Group) else list(args)
    for param, n in counts.items():
        if n < 2:
            continue
        names = _names_given(param, seen)
        both_ways = (set(names) & set(param.opts)) and (set(names) & set(param.secondary_opts))
        if not param.is_flag or both_ways:
            raise click.UsageError(_repeated_text(command, param, n, names), ctx=ctx)


def _names_given(param, args):
    """The names ``param`` came under in ``args``, in order, each once.

    A token equal to a name, or ``name=value``; nothing after ``--``. Never a
    prefix match: ``--content-file`` is not ``--content``. Only for the
    message and for telling a flag's two directions apart; the count is the
    parser's. A value that is literally ``--no-x`` beside two ``--x`` would
    read as both ways; accepted, since nobody writes that.
    """
    names = param.opts + param.secondary_opts
    out = []
    for token in args:
        if token == "--":
            break
        for name in names:
            if (token == name or token.startswith(name + "=")) and name not in out:
                out.append(name)
    return out


def _repeated_text(command, param, n, names):
    label = "/".join(param.opts + param.secondary_opts)
    given_as = f" (as {', '.join(names)})" if len(param.opts + param.secondary_opts) > 1 else ""
    if param.is_flag:
        return f"{label} was given both ways{given_as}; give one."
    text = f"{label} was given {n} times{given_as}; it takes one value."
    hint = _several_blocks_hint(command) if "--content" in param.opts else None
    return f"{text} {hint}" if hint else text


def _several_blocks_hint(command):
    """How several blocks go into one call, by what the command can take.

    ``--tree`` first: it is the explicit way and needs no indentation rule,
    even where ``--content`` is read as an outline too (``insert-block``).
    """
    if any("--tree" in p.opts for p in command.params):
        return "To write several blocks, pass them as --tree, one line each."
    if command.reads_content_as_outline:
        return 'Put several blocks into one --content, one "- " line each.'
    return None
