"""The ways a write can end without being done or proven.

Each type carries a ``reason`` for ``--json`` and the fields an agent needs
to act on it; the error handler in ``output`` turns any of them into the
same error object. Not click.ClickException: under ``--json`` that prints
neither JSON nor a reason (measured), so a block open in the editor and a
write Logseq ignored would read the same.

A leaf module, importing nothing from the package: ``api`` and
``strictinsert`` raise these and ``output`` catches them, and so
``strictinsert`` and ``output`` depend on the error types, not on the HTTP
client. ``api`` imports the names, so ``from logseq_cli.api import
WriteNotVerified`` works.

No type has a ``writes_landed`` field: the handler adds that from the API's
own count, for every type alike, and a field of the same name would collide
with it.
"""
from dataclasses import dataclass, field


class WriteRefused(Exception):
    """A write the CLI did not do, or cannot show Logseq did.

    Never raised itself: it has no ``reason``, only each subclass does.
    ``message`` is the whole sentence; whether earlier writes of the call
    landed is added by the error handler, not here.
    """

    reason: str

    def __init__(self, message: str, *, reason: str | None = None, balance=None, **fields):
        super().__init__(message)
        self.fields = fields    # go to the --json error object
        # Attributes, not fields: what is in ``fields`` goes out as JSON.
        if reason is not None:
            self.reason = reason    # this instance's, in place of the type's
        self.balance = balance      # the call's checked balance, when taken already
        self.landed = ()            # (uuid, text read) of a batch's blocks that landed


class EditorOpen(WriteRefused):
    """The block is open in Logseq's editor. Fields: block, page."""
    reason = "open_in_editor"


class BlockChanged(WriteRefused):
    """The block no longer holds the text the caller read and meant to replace,
    or, before a removal, it or a block under it changed since it was read.
    Field: block."""
    reason = "block_changed"


class AmbiguousTarget(WriteRefused):
    """Several blocks match the one a write replaces, and taking the first
    would overwrite one the caller could not tell from the others. Field:
    matches (their uuids)."""
    reason = "ambiguous"


class HeadingInContent(WriteRefused):
    """The content holds the heading it is written under: written, it would
    be a second such heading on the page, and the next write under it would
    be refused as ambiguous. Field: heading."""
    reason = "heading_in_content"


class BlockRefsInto(WriteRefused):
    """((block-refs)) from elsewhere point into blocks the write would remove
    (add-journal-block --upsert-heading replacing children). Field: refs."""
    reason = "block_refs"


class BlockNotFound(WriteRefused):
    """The block the caller meant is gone: found out before the write it
    refuses, or by the write itself, when Logseq answered a write anchored
    on it with null (a call may have written other blocks before, as
    copy-block does). Never a block this call wrote: that is WriteReverted.
    Field: id (or content and page, for a block picked by its text)."""
    reason = "block_not_found"


class EditorStateUnknown(WriteRefused):
    """checkEditing answered something not understood. Field: answer."""
    reason = "editor_state_unknown"


class LogseqWriteError(WriteRefused):
    """Logseq answered a write with an error object. Fields: method, logseq_message."""
    reason = "logseq_error"


class PageExists(WriteRefused):
    """createPage on a page that exists would drop the properties. Field: page."""
    reason = "page_exists"


class PreconditionFailed(WriteRefused):
    """The block no longer is what the caller said it read. Fields: the
    ``expected_*`` the call gave, ``actual_marker`` (None for a block without
    one) and ``first_line``. Never the current hash: with it, a caller could
    repeat its old text in one step and write over what the check protects."""
    reason = "precondition_failed"


class PreconditionRequired(WriteRefused):
    """The call changes a block it read and gave no precondition, which it owes.
    Fields: source (a list of "config", "env", "flag"; empty when the command
    asks for it whatever the switch says), config_path (None when no config
    file was found), options (the ones, any of which would do)."""
    reason = "precondition_required"


class DuplicateSource(WriteRefused):
    """move-block got the same block twice in its --id list (compared in lower
    case). Field: ids (the list as given)."""
    reason = "duplicate_source"


class SourceInSource(WriteRefused):
    """move-block got a block and also one inside its subtree: moving the
    outer one takes the inner one along, so naming it as well is a second
    reading the CLI does not guess at. Fields: source, inside (the block it
    lies in)."""
    reason = "source_in_source"


class ExpectHashCount(WriteRefused):
    """move-block got --expect-hash, but not one per --id; the n-th hash
    belongs to the n-th id. Fields: ids, hashes (the two counts)."""
    reason = "expect_hash_count"


class RenameRefused(WriteRefused):
    """renamePage onto an empty or taken name. Fields: old, new, why ("empty" | "exists")."""
    reason = "rename_refused"


class ReadOnly(WriteRefused):
    """Writes are switched off. Fields: source (a list of "config", "env",
    "flag"), config_path (None when no config file was found)."""
    reason = "read_only"


class WriteNotVerified(WriteRefused):
    """The write did not show in Logseq. Fields: method, target, expected, got."""
    reason = "write_not_verified"


class WriteReverted(WriteRefused):
    """What the call wrote is no longer all there: Logseq dropped or changed
    blocks after their proofs held, as it does when it reads a page file
    again from disk. ``balance`` names them."""
    reason = "write_reverted"


# How many blocks a message names per list; --json carries them all.
_LISTED = 10
# How much of a block's text a message and --json carry.
_TEXT_CUT = 60


def _short(text: str) -> str:
    line = (text or "").split("\n", 1)[0]
    return line if len(line) <= _TEXT_CUT else line[:_TEXT_CUT - 1] + "…"


@dataclass
class Balance:
    """What the blocks a call wrote hold when checked again by uuid.

    ``written``: blocks the call wrote or changed, and ``remaining`` of
    them as written. ``gone``: blocks no block has the uuid of any more;
    ``changed``: there, but with another hash than the proof read, away from
    where they were moved, or removed by the call and back. Both as
    ``(uuid, text)``. ``removed``: blocks the call removed. ``unchecked``:
    why the check could not be made, and then nothing else holds."""
    written: int = 0
    remaining: int = 0
    gone: list = field(default_factory=list)
    changed: list = field(default_factory=list)
    removed: int = 0
    unchecked: str | None = None

    @property
    def lost(self) -> bool:
        return bool(self.gone or self.changed)

    def fields(self) -> dict:
        """The --json fields, complete: an agent writes the missing blocks
        from them, and they are no longer than what it sent."""
        if self.unchecked or not (self.written or self.changed):
            return {}
        return {"writes_remaining": self.remaining,
                "writes_gone": [{"uuid": u, "text": _short(t)} for u, t in self.gone],
                "writes_changed": [{"uuid": u, "text": _short(t)} for u, t in self.changed]}


def _listed(blocks) -> str:
    named = ", ".join(f'"{_short(t)}" ({u[:8]}...)' if t else f"({u[:8]}...)"
                      for u, t in blocks[:_LISTED])
    more = len(blocks) - _LISTED
    return named + (f", and {more} more (see --json)" if more > 0 else "")


def partial_state(landed: int, balance: Balance | None = None) -> str:
    """What a retry would meet: the writes that landed, and, from
    ``balance``, which of them are still there.

    No rollback (design note "Exit status"): writes before the failure stay.
    The balance is checked by uuid when the failure is reported, so it says
    "checked now" and promises nothing beyond the call: Logseq can read a
    page again from disk at any time. Without a balance (an API that keeps
    no book, as in tests that replace it) the count alone is said.
    """
    if not landed and (balance is None or not (balance.written or balance.changed)):
        return "Nothing was written."
    if balance is None:
        return (f"{landed} earlier write(s) in this call landed and remain "
                "(no rollback); check before retrying.")
    if balance.unchecked:
        return (f"{landed} earlier write(s) in this call landed; whether they are still "
                f"there could not be checked: {balance.unchecked}. Read the page before "
                "writing again.")
    if not balance.written and not balance.changed:
        what = "removals, still removed when checked now" if balance.removed \
            else "pages or block ids; not checked again"
        return f"{landed} earlier write(s) in this call landed ({what})."
    n = balance.written
    head = f"{n} block{'s' if n != 1 else ''} written in this call (no rollback); checked now: "
    if not balance.lost:
        return head + ("it is still there." if n == 1 else f"all {n} are still there.")
    parts = [f"{balance.remaining} {'is' if balance.remaining == 1 else 'are'} still there"]
    if balance.gone:
        parts.append(f"{len(balance.gone)} {'is' if len(balance.gone) == 1 else 'are'} "
                     f"not found under their uuid: {_listed(balance.gone)}")
    text = head + ", ".join(parts) + "."
    if balance.changed:
        text += (f" {len(balance.changed)} {'was' if len(balance.changed) == 1 else 'were'} "
                 f"changed since they were written: {_listed(balance.changed)}; read them "
                 "before writing again.")
    if balance.gone:
        text += (" A block not found may stand under a new uuid if Logseq read the page "
                 "again: read the page, then write only what is missing.")
    return text
