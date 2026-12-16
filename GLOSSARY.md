# logseq-cli

A command-line interface to a Logseq graph over Logseq's local HTTP API, built
for a caller that is a script or an AI agent rather than a person at a prompt.

## Language

### The CLI surface

**Command**:
One operation the CLI performs, implemented as one decorated function.
There are 37.
_Avoid_: subcommand, verb, action

**Command Name**:
A string that invokes a Command. A Command usually has one, but may have
several — `remove-block` and `delete-block` reach the same Command. There are
38 names for 37 Commands.
_Avoid_: command alias, alias

**Canonical Name**:
The Command Name a Command is defined under, and the one the documentation
uses. `remove-block` is canonical; `delete-block` exists so that the most
common wrong guess works instead of erroring out.
_Avoid_: primary name, real name

**Parameter Alias**:
A second spelling of one option, accepted interchangeably. Every option taking
a page name accepts both `--page` and `--name`.
_Avoid_: alias, option alias, flag alias

**Registry**:
The set of Command Names Click resolves against, i.e. `cli.commands`. It is
the only authority on which Commands exist; the help text is a rendering of
it, not a second source.
_Avoid_: command list, command table

### The graph

**Page Alias**:
A Logseq alias — an alternative name under which a page can be addressed
inside the graph. Unrelated to Command Name and Parameter Alias. Logseq's API
does not resolve it; the CLI does, by the rule Logseq's UI follows (ADR 0002).
_Avoid_: alias (unqualified)

**Journal Page**:
The page Logseq keeps for one calendar day. Addressed by date, not by title.
_Avoid_: daily note, diary entry

**Block**:
One bullet in a page, with an identity of its own and possibly children.
_Avoid_: node, item, entry

**Id Line**:
A line `id:: <uuid>` in a Block's text. Logseq reads it as the Block's uuid,
not as content, so whoever writes one decides which Block the uuid names.
_Avoid_: id property, uuid line

**Reference**:
A mention of another page or Block inside a Block's text: a Block Ref, a page
link `[[name]]` or a tag `#name`. Logseq records all three as the Block's refs.
_Avoid_: link (for the whole family)

**Block Ref**:
`((uuid))` in a Block's text, standing for the Block with that uuid. The one
kind of Reference that points at a Block rather than a page.
_Avoid_: block reference link, embed

**File Reload**:
Logseq reading a page's Markdown file again from disk and taking its state
over what its database held: whatever was written to the page after the
file's state is gone, possibly in the middle of a call. Blocks the file still
holds keep their uuids (measured, 0.10.15); blocks written during such a call
have been seen under new uuids. Not the CLI's own reading back of a Block
after a write or before one (`block_changed`), which reads the database.
_Avoid_: re-read, refresh, sync

**Task**:
A Block Logseq reads as a task: one with a Marker. Text that only looks like
one — `TODO:`, a lower-case `todo`, `TODO` followed by a line break, a
Markdown checkbox — is not a Task.
_Avoid_: todo (for the Block), checkbox, to-do item

**Marker**:
The keyword at the start of a Task's text that states where it stands —
`TODO`, `DOING`, `DONE` and others. Logseq's parser fixes which keywords are
Markers; the graph's config only picks the ones new Tasks get.
_Avoid_: status keyword, workflow keyword

**Task State**:
Where a Task stands, read from its Marker as Logseq draws it: open (an empty
box for `NOW`, `LATER`, `TODO`, `DOING`, `IN-PROGRESS`, `WAIT` and `WAITING`;
`STARTED`, which Logseq parses but draws no box for, counts as open too), done (a ticked box:
`DONE`) or cancelled (no box, struck through: `CANCELED`, `CANCELLED`).
Cancelled is not done.
_Avoid_: status (unqualified), complete, closed

### Guarantees the tool makes

**Refusal**:
The tool declining a call it will not perform — bad input, a missing page, an
ambiguous match. Distinct from a failure: nothing broke, and no data was
touched.
_Avoid_: error, rejection

**Note**:
A line on stderr, starting `Note:`, that tells the caller something without
refusing: what the tool changed on the way, what it left out of the output, or
what Logseq will make of the text. A Refusal may still follow it.
_Avoid_: hint, info

**Strict Insert**:
The contract that a write either lands where it was asked to land or is
refused. It exists because Logseq answers some failed writes with HTTP 200 and
a `null` body, so a write is verified after the fact rather than trusted. A
proof holds for its moment, and a File Reload can undo it: a call that wrote
through two or more write requests checks at its end, by uuid, that what it
wrote is still there, and a failure says what is.
_Avoid_: safe write, verified write

**Precondition**:
What a caller says it read before it changes a Block: the Hash (or
Tree Hash) of the block, or for `set-todo-status` its marker. The write is
refused, with `precondition_failed`, unless the block is still what the caller
read. It guards the caller's decision across calls, which Strict Insert (was
my write stored) and the `block_changed` re-read (did the block change between
this command's own read and its write) do not: only the caller knows what it
read. `[safety] require_preconditions` makes a Precondition mandatory.
_Avoid_: lock, guard, version check

**Hash**:
A short digest of one Block's content, shown as `hash` by the read commands
with `--json`, and by the writes of five commands as the Block's hash after
the write (`add-journal-block --upsert-heading` carries its Tree Hash too). It sees text, properties and the DONE lines of the logbook; it
ignores collapsing, `id::` lines, clock lines and where the block stands, so
moving a block does not change it. Compared by value, never ordered.
_Avoid_: version, etag, checksum

**Tree Hash**:
The Hash of a Block together with everything under it, content and order
(`tree_hash` of `get-block --json`, and of `add-journal-block --upsert-heading`
with `--json`). The Precondition of `remove-block`, and of an upsert that
replaces a Block's children, since the hash of the block alone would not see a
child added after the read. Also
the check before every removal of a block a command read: a removal cascades,
so the block is read again just before the delete and refused with
`block_changed` when its Tree Hash is another (`copy-block --remove`, which
compares with the state it copied, `remove-block`, and the page's property
block that `remove-property` removes with its last key).
_Avoid_: subtree hash, deep hash

**Dry Run**:
A preview of a write that performs no write. Available on every Command that
writes.
_Avoid_: simulation, test mode
