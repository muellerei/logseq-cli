"""How every command speaks: results on stdout, failures on stderr.

Kept apart from the commands so that one answer to "what does --json look
like" serves all of them, and so a command module cannot quietly grow its own.
"""
import functools
import json
import sys

import click
import requests

from logseq_cli.api import BadResponseError, DatalogQueryError, LogseqAPI
from logseq_cli.config import ConfigError
from logseq_cli.datalog import InvalidKeywordError
from logseq_cli.headings import TitleHeadingOnly
from logseq_cli.blocktext import IdLineError, SplitBlockError
from logseq_cli.notes import hold_notes, release_notes, take_notes
from logseq_cli.safety import guard_preconditions, guard_write
from logseq_cli.pagenames import AliasError, AmbiguousAliasError, resolve_page, resolve_page_to_write
from logseq_cli.writerefused import (
    WriteNotVerified, WriteRefused, WriteReverted, partial_state,
)


def on_failure(sentence: str, **fields) -> None:
    """Say ``sentence`` and add ``fields`` to every failure of the rest of
    the call, refused or cut off: what only the command knows about what its
    landed writes left behind (copy-block: where the copy is). One call; a
    later one replaces it. Both ways a failure is reported read it, so the
    command needs no ``try`` of its own per kind of failure."""
    ctx = click.get_current_context(silent=True)
    if ctx is not None and isinstance(ctx.obj, dict):
        ctx.obj["on_failure"] = (sentence, fields)


def _with_on_failure(message: str, fields: dict) -> tuple:
    """``message`` and ``fields`` with what the command left with
    :func:`on_failure` added, the sentence last."""
    ctx = click.get_current_context(silent=True)
    obj = ctx.obj if ctx is not None and isinstance(ctx.obj, dict) else {}
    sentence, own = obj.get("on_failure") or ("", {})
    return (f"{message} {sentence}" if sentence else message), {**fields, **own}


def _balance(api, *, reachable: bool = True):
    """The call's balance (``LogseqAPI.balance``), or ``None`` for an API
    that keeps no book: a stand-in in tests, whose ``balance`` would answer
    whatever a mock answers. Asked only once a write landed or one of the
    call's writes left an expectation, so a failure before any write reads as
    it always did and costs no request."""
    if not isinstance(api, LogseqAPI) or not (api.writes_landed or api.expected):
        return None
    return api.balance(reachable=reachable)


def _check_what_was_written() -> None:
    """At the end of a call that wrote through two or more write requests,
    check by uuid that what it wrote is still there, and fail if not.

    Every proof held when it was made, but Logseq can read a page file again
    from disk in the middle of a call and drop what was written since; a
    call whose next anchor survived then ran through and exited 0 with
    blocks missing. One request is left alone: its proof read the block
    moments before, and a read after that is one this call cannot see
    either way. The output is already printed, so the error says which of
    it no longer holds. Raised inside the wrapper's ``try``, so the
    ``WriteRefused`` branch reports it with what ``on_failure`` holds."""
    ctx = click.get_current_context(silent=True)
    obj = ctx.obj if ctx is not None and isinstance(ctx.obj, dict) else {}
    api = obj.get("api")
    if not isinstance(api, LogseqAPI) or api.expecting_writes < 2:
        return
    balance = api.balance()
    if balance.unchecked:
        raise WriteNotVerified(
            "The check at the end of the call could not read back the blocks it "
            "wrote, so the output above may name blocks that are gone.", balance=balance)
    if balance.lost:
        raise WriteReverted("The output above names blocks that are gone or changed; "
                            "do not use their uuids.", balance=balance)


def _after_writes(message: str, *, reachable: bool = True) -> tuple:
    """``message`` and the fields for a failure of the connection, which can
    come after writes of the same call landed, and between a write and its
    proof: say both, as a refusal says the first. Nothing is added before
    the first write, so a read or a first contact reads as it always did.

    The counts come from the call's LogseqAPI, when the command has one, and
    the balance from reading its blocks again, unless Logseq refused the
    connection (``reachable``)."""
    ctx = click.get_current_context(silent=True)
    obj = ctx.obj if ctx is not None and isinstance(ctx.obj, dict) else {}
    api = obj.get("api")
    landed = getattr(api, "writes_landed", 0)
    unproven = getattr(api, "write_unproven", None)
    fields = {}
    if unproven:
        message = f"{message} Whether {unproven} landed is not known."
        fields["unproven_write"] = unproven
    if landed:
        balance = _balance(api, reachable=reachable)
        message = f"{message} {partial_state(landed, balance)}"
        fields.update(balance.fields() if balance else {})
    elif unproven:
        message = f"{message} No earlier write of this call landed."
    if landed or unproven:
        fields["writes_landed"] = landed
    return _with_on_failure(message, fields)


def handle_connection_error(func):
    """Catch transport-level errors and report them like every other failure.

    These two are what a caller hits first: Logseq not running, or a wrong
    token. Reporting them as prose while ``--json`` was asked for would hand an
    agent unparseable text exactly at first contact, so they go through
    :func:`fail`, which honours ``--json`` and keeps errors on stderr.

    ``as_json`` is read from the wrapped command's kwargs; Click passes every
    option by name, so it is there whenever the command declares the flag.

    ``functools.wraps`` carries ``__module__`` and ``__wrapped__`` across, not
    only the name and the docstring. ``tests/test_dry_run_coverage.py`` unwraps
    each callback and parses the module that ``__module__`` names; a wrapper
    built by hand reports the module that defines *this* decorator instead, so
    once the commands live elsewhere the scan would look in the wrong file and
    find no writing command at all.

    Under ``--json`` it also holds the command's notes (``notes.print_note``) until
    the command ends: :func:`fail` puts them in the error object, and
    otherwise they are printed at the end, after the result.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        as_json = bool(kwargs.get("as_json"))
        if as_json:
            hold_notes()
        try:
            # After click has parsed the options, before the command's first
            # request: a command that writes (WriteCommand) refuses here when
            # writes are off, and then when it owes a precondition it was not given.
            ctx = click.get_current_context(silent=True)
            if ctx is not None and getattr(ctx.command, "writes", False):
                guard_write()
                guard_preconditions(ctx.command, ctx.params)
            result = func(*args, **kwargs)
            _check_what_was_written()
            return result
        # The four failures of the connection can come after writes of the
        # call landed, or with one sent and not proven: _after_writes adds
        # what a retry would meet.
        except requests.ConnectionError:
            message, fields = _after_writes(
                "Cannot connect to Logseq API. "
                "Is Logseq running with the HTTP API enabled?", reachable=False)
            fail(message, as_json=as_json, reason="connection_refused", **fields)
        except requests.Timeout:
            # A read that took longer than the request timeout. It used to be
            # a traceback, and a rare one, while scans swallowed read errors;
            # they reach the caller now (#93), so it gets a reason like the rest.
            message, fields = _after_writes("Logseq did not answer in time.")
            fail(message, as_json=as_json, reason="timeout", **fields)
        except BadResponseError as e:
            message, fields = _after_writes(str(e))
            fail(message, as_json=as_json, reason="bad_response", **fields)
        except requests.HTTPError as e:
            status = e.response.status_code
            hint = ("Check --token: Logseq rejected it." if status in (401, 403)
                    else None)
            message, fields = _after_writes(f"HTTP {status} - {e.response.text}")
            fail(
                message,
                as_json=as_json,
                reason="http_error",
                status_code=status,
                **({"hint": hint} if hint else {}),
                **fields,
            )
        except DatalogQueryError as e:
            # Not a transport error: the connection is healthy, Logseq rejected
            # the query itself. A distinct reason keeps agents from running
            # doctor (which reports OK) and falling back to the filesystem.
            fail(
                str(e),
                as_json=as_json,
                reason="datalog_query_failed",
                query=e.query,
            )
        except ConfigError as e:
            # Nothing was sent and nothing is wrong with Logseq: a setting that
            # describes the user's graph is missing or their config is broken.
            # Its own reason keeps an agent from retrying or blaming the
            # connection; the message names the setting and the file.
            fail(
                str(e),
                as_json=as_json,
                reason="config_error",
            )
        except SplitBlockError as e:
            # Refused before the write: the text would not come back from the
            # page file as the block written (#47). A usage error, like the
            # other refusals of --content, with the line for an agent to fix.
            fail(
                str(e),
                as_json=as_json,
                exit_code=2,
                reason="splits_into_blocks",
                line=e.line,
                kind=e.kind,
            )
        except WriteRefused as e:
            # A write refused or not proven. The partial state
            # comes from the API's count, not from the type: a refusal that
            # falls after writes of the same call landed (copy-block --remove
            # with its source open) must say so, and one raised outside the
            # central write says it too. Exit 1 for all of them.
            # The balance is read once, here, unless the code that raised
            # read it already (e.balance).
            api = click.get_current_context().obj["api"]
            landed = api.writes_landed
            balance = e.balance if e.balance is not None else _balance(api)
            message, fields = _with_on_failure(
                f"{e} {partial_state(landed, balance)}",
                {**e.fields, **(balance.fields() if balance else {}), "writes_landed": landed})
            fail(message, as_json=as_json, reason=e.reason, **fields)
        except IdLineError as e:
            # Refused before the write, like a line that splits the block: the
            # text would give the block another uuid (#56).
            fail(
                str(e),
                as_json=as_json,
                exit_code=2,
                reason="id_line",
                line=e.line,
            )
        except TitleHeadingOnly as e:
            # Refused before the write: the text is empty once the heading
            # the page shows anyway is dropped.
            fail(str(e), as_json=as_json, reason="empty_content", page=e.page)
        except AmbiguousAliasError as e:
            # Logseq would take the first of the pages; the CLI names them all
            # and lets the caller choose, so no read or write guesses.
            fail(
                str(e),
                as_json=as_json,
                reason="ambiguous_alias",
                page=e.name,
                ambiguous=e.candidates,
            )
        except AliasError as e:
            fail(
                str(e),
                as_json=as_json,
                reason="alias",
                page=e.ref.requested,
                alias_of=e.ref.page,
            )
        except InvalidKeywordError as e:
            # The connection is healthy and no query was sent; the input was
            # rejected before building. A distinct reason keeps this out of the
            # "connection down" path an agent would otherwise take.
            fail(
                str(e),
                as_json=as_json,
                reason="invalid_property_key",
            )
        finally:
            # A failure through fail() took them; any other end prints them.
            release_notes()
    return wrapper


def note_alias(ref, as_json: bool) -> None:
    """Say on stderr that a name was an alias, in text mode only.

    Under --json a result that names the page carries ``alias_of`` instead,
    and a note would say it twice.
    """
    if ref.redirected and not as_json:
        click.echo(f"Note: '{ref.requested}' is an alias of '{ref.page}'.", err=True)


def follow_page(api, name: str, as_json: bool):
    """The page ``name`` means (see pagenames), said on stderr if an alias.

    One call for both, so no command follows an alias without saying so.
    """
    ref = resolve_page(api, name)
    note_alias(ref, as_json)
    return ref


def follow_page_to_write(api, name: str, as_json: bool):
    """:func:`follow_page` for a write: ``(PageRef, PageToWrite)`` from
    pagenames.resolve_page_to_write, the alias said on stderr."""
    ref, target = resolve_page_to_write(api, name)
    note_alias(ref, as_json)
    return ref, target


def follow_pages(api, names, as_json: bool):
    """:func:`follow_page` for each of a batch, an ambiguous alias per name.

    Returns ``(refs, ambiguous)``: ``None`` in ``refs`` where ``ambiguous``
    holds the candidates, so the other names are still read, as a missing
    page does not cost the batch either.
    """
    refs, ambiguous = [], {}
    for name in names:
        try:
            refs.append(follow_page(api, name, as_json))
        except AmbiguousAliasError as e:
            ambiguous[name] = e.candidates
            refs.append(None)
    return refs, ambiguous


def ambiguous_message(ambiguous: dict) -> str:
    """One sentence per alias two pages claim, for a batch's final error."""
    return " ".join(str(AmbiguousAliasError(n, c)) for n, c in ambiguous.items())


def json_text(data) -> str:
    """``data`` as the JSON every command prints, without the final newline.

    Split out for the reads that measure their output before printing it
    (``--max-chars``): they must measure the same text :func:`output` prints.
    """
    return json.dumps(data, indent=2, default=str)


def output(data, as_json: bool, human_formatter=None):
    """Output data as JSON or human-readable text."""
    if as_json:
        click.echo(json_text(data))
    elif human_formatter:
        click.echo(human_formatter(data))
    else:
        click.echo(data)


def fail(message: str, as_json: bool = False, exit_code: int = 1, **fields):
    """Report an error and exit with ``exit_code`` (never returns).

    Errors always go to **stderr**, never stdout — stdout stays reserved for
    payload, so a caller parsing stdout as JSON is never handed an error object
    where data was expected. With ``--json`` the error is emitted as a JSON
    object (``{"error": ..., ...fields}``) so agents can parse it structurally
    instead of scraping prose; without it, a plain ``Error: ...`` line.

    ``fields`` adds context keys (e.g. ``id=...``, ``page=...``) to the JSON form,
    and ``notes`` the notes held until then (``notes.print_note``), since a line of
    its own in front of the object would make stderr no JSON.
    """
    if as_json:
        notes = take_notes()
        payload = {"error": message, **fields, **({"notes": notes} if notes else {})}
        click.echo(json.dumps(payload, indent=2, default=str), err=True)
    else:
        click.echo(f"Error: {message}", err=True)
    sys.exit(exit_code)


def before_empty_fields(anchor) -> dict:
    """``before_empty_block`` for the JSON of a write that went before the empty
    blocks at the end of its section (#110), nothing for one that did not;
    ``anchor`` is the first of them."""
    return {"before_empty_block": anchor} if anchor else {}


def would_go_before_fields(anchor) -> dict:
    """``would_go_before_empty_block`` for a preview, the way
    :func:`before_empty_fields` is for the run."""
    return {"would_go_before_empty_block": anchor} if anchor else {}


def uuid_fields(uuids: list) -> dict:
    """Standard {uuid, uuids} pair for command JSON output.

    uuid = root/first created block (or None); uuids = all created in DFS pre-order.
    Single source of truth for the creation-command output shape so add-note-content,
    insert-block, add-journal-block and add-journal-content stay consistent.
    """
    return {"uuid": uuids[0] if uuids else None, "uuids": list(uuids)}
