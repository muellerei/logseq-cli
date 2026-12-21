# logseq-cli: Agent Reference

Working on this repository rather than using the tool? See
[CONTRIBUTING.md](CONTRIBUTING.md) for the tests, the link check and the
conventions a change follows. The domain vocabulary is in
[GLOSSARY.md](GLOSSARY.md).

Instructions for any AI agent or automation tool driving logseq-cli from a
shell. Nothing here is specific to one assistant: the CLI is a plain Python
package (`click`, `requests`) with no vendor coupling.

What makes it scriptable:

- `--json` on **every** command; payload goes to stdout, nothing else does
- errors go to **stderr**, so stdout can be parsed unconditionally; under
  `--json` as a JSON object, a write refused or not proven always with a
  `reason` (see "A Write Refused or Not Proven"). Some come as a plain
  `Error:` line instead: errors from the command line itself and some input
  checks
- notes (`Note:`, a warning) go to stderr too; under `--json` they follow
  the result, and a failure carries them in its error object as `notes`,
  so its stderr stays one JSON object
- exit 0 when the call did what it says, non-zero when it did not, including
  "not found"; the error says why. The number itself carries no meaning, so
  do not branch on 1 versus 2
- `--dry-run` on every command that writes, showing the state it would replace

This file is the reference for an agent that has chosen the tool. The one
that decides whether to use it at all is the skill,
[`skills/logseq-cli/SKILL.md`](skills/logseq-cli/SKILL.md), which points here.

## Setup Check

```bash
# 1. CLI is installed
logseq-cli --version

# 2. Connectivity, token, API and graph access in one call
logseq-cli --token "TOKEN" doctor --json

# 3. Put the token in the environment for every call after this one
export LOGSEQ_TOKEN="TOKEN"
```

Every example below assumes `LOGSEQ_TOKEN` is set. Pass `--token` only to
override it — for a second graph, say. Prefer the environment variable:
command-line arguments are visible to any process via `ps` and land in the
shell history.

`doctor` checks each step separately, so a failure names which one broke rather
than leaving you to guess between "Logseq is down" and "the token is wrong". It
also reports the config file, if there is one, and which `[graph]` settings it
carries — see [docs/configuration.md](docs/configuration.md).

Requires Python 3.10 or newer. `click`, `requests` and (on 3.10 only) `tomli`
are installed with the package; nothing else is needed at runtime.
Both also surface on any other command as `{"error": ..., "reason":
"connection_refused" | "http_error"}` on stderr, with a non-zero exit.

While Logseq runs, read and write through the CLI, not the Markdown files:
the files do not know aliases, backlinks or where a task was carried, and a
write to them is not checked. If Logseq is not running, the files may be read
(see "Connection Errors" below), but nothing is written: stop and say that
Logseq has to run.

## The 5 Core Workflows

### 1. Read a Page

```bash
# Human-readable
logseq-cli get-page --name "Page Name"

# JSON (for parsing)
logseq-cli get-page --name "Page Name" --json

# Logseq-compatible markdown (for export)
logseq-cli get-page --name "Page Name" --format markdown --no-backlinks

# Large page: outline first (headings + uuids, nested as the sections are),
# then one section
logseq-cli get-page --name "Page Name" --outline
logseq-cli get-page --name "Page Name" --heading "## Log"

# Cut to size; stderr names what was withheld and the block to continue at
logseq-cli get-page --name "Page Name" --max-chars 20000
logseq-cli get-page --name "Page Name" --max-chars 20000 --from-block <uuid>
```

Do not cut a read with `head`: the cut lands mid-block and nothing says what
is missing. `--max-chars` cuts between blocks and reports the rest. It counts
what is printed, so `--json` reaches it several times sooner. Repeat the
command with `--from-block` and the uuid from the note until the note names
no `--from-block`. A note that names the `--max-chars` a block needs instead
ends the chain: raise the cap, or read that block alone with
`get-block --id <uuid> --no-children`. The same
two flags work on `get-journal-range`. Without `--max-chars`, `get-page` and
`get-journal-range` note on stderr an output over 20000 characters, with its
size and the options that still narrow it; stdout is unchanged.

### 2. Write to Journal

```bash
# Single entry under default heading (from LOGSEQ_JOURNAL_HEADING env var)
logseq-cli add-journal-block --content "**14:30** Meeting notes"

# Under a specific heading
logseq-cli add-journal-block --under-heading "## Meeting" --content "Agenda item"

# Hierarchical content (multiple nested blocks)
logseq-cli add-journal-content --content "- ## Notes\n\t- Point 1\n\t- Point 2"

# Preview without writing
logseq-cli add-journal-block --dry-run --content "Test entry"

# Retroactive entry (past date)
logseq-cli add-journal-block --date 2026-04-03 --content "**14:30** Late note"

# Top-level (ignore heading env var)
logseq-cli add-journal-block --top-level --content "Top-level block"
```

Text with apostrophes, quotes or umlauts is safer from a file than through
shell quoting: on `update-block`, `insert-block`, `add-note-content` and
`add-journal-content`, `--content-file FILE` (`-` reads stdin) is `--content`
read from the file, with the same rules. `create-page` and the deprecated
`add-journal-entry` do not have it. On `add-journal-block` the file is read as one
tree instead, so flush `- ` lines become sibling blocks.

```bash
logseq-cli update-block --id "$U" --content-file note.md
printf 'Alice'"'"'s note\n' | logseq-cli insert-block --child-of "$U" --content-file -
```

`add-journal-block`, `add-journal-content`, `add-note-content` and
`add-block-ref` print the uuid of the block they wrote (the root, for a tree)
on one `  uuid: ...` line, so a follow-up `find-block` to recover it is not
needed. `insert-block` prints one such line per block, root first, unless
`--quiet`.

The heading given to `--under-heading` (or the default one) is found at any
depth; plain text such as `Notes` only at the top level. A page that has it
twice is refused with `ambiguous` (see the table below): make the page unique
first, never retry with `--top-level`. A missing heading is created, with a
note on stderr, and under `--json` a write under a heading carries
`heading_created` (`true` or `false`), plus `similar_heading` (`uuid`,
`content`) when a heading with the same text exists at another level, which
usually means the level given was wrong.

### 3. Search and Query

```bash
# Page name search
logseq-cli search-pages --query "keyword"

# Natural language query (supports German and English)
logseq-cli smart-query --request "open tasks"
logseq-cli smart-query --request "offene aufgaben"
logseq-cli smart-query --request "erledigt"

# Raw Datalog query
logseq-cli smart-query --advanced --request '[:find (pull ?b [*]) :where [?b :block/marker "TODO"]]'

# Find backlinks
logseq-cli get-backlinks --name "Page Name"

# The uuid of the one block to write to; fails on no match and on several
# (--first would pick one of several without a word on stdout)
U=$(logseq-cli find-block --content "tag support" --page "Project Alpha" --exactly-one --uuid-only)
```

### 4. Manage TODOs

```bash
# All open tasks
logseq-cli get-todos

# Filter by marker
logseq-cli get-todos --status TODO --status DOING

# Filter by state: open (the default), done or cancelled
logseq-cli get-todos --state done

# Filter by page (substring)
logseq-cli get-todos --page "Project Alpha"

# Filter by tag
logseq-cli get-todos --tag urgent

# Only tasks whose block stands on a journal page (or on any other page: `page`)
logseq-cli get-todos --page-type journal

# Filter by what the task says (regex, case-insensitive)
logseq-cli get-todos --match "review|contract" --json
# --json: {"todos": [{marker, content, page, uuid, hash, journal_day?, ...}], "count": N}

# Tasks standing in a date range, including ones carried forward by ((block-ref))
logseq-cli get-todos --from 2026-09-14 --to 2026-09-16 --json

# Journal tasks older than a date, by the day of their own block
logseq-cli get-todos --page-type journal --no-follow-refs --to 2026-09-01 --json

# Mark as done
logseq-cli set-todo-status --id UUID --status DONE

# ... or without knowing the UUID (aborts if the text matches several blocks)
logseq-cli set-todo-status --content "Task" --page "Page" --status DONE

# Follow a ((uuid)) reference in a journal to the original block
logseq-cli set-todo-status --id JOURNAL-REF-UUID --status DONE --follow-refs
```

`--follow-refs` follows a block that holds only `((uuid))` or
`{{embed ((uuid))}}`, and on through every such block, and changes the block
at the end; `followed` in `--json` lists the blocks it passed. A chain that
loops or reaches a missing block is refused and nothing is written.

`set-todo-status` changes a task only. A block Logseq reads no marker in
(`todo x`, `TODO:`, `TODO` followed directly by a line break) is refused with
`not_a_task`, and nothing is written; so is a block whose marker is not at the
start of the text, and a block that only points to another one (the message
names `--follow-refs`). `--content` that matches blocks but no task is refused
with `no_task_matches`, unless `--follow-refs` is given. A heading task
(`## TODO x`) keeps its heading: `## DONE x`.

Do not use `replace-text` to change a marker: it rewrites by text match, so it
also hits the word elsewhere on the page and silently retypes the rest of the
line. `set-todo-status` swaps only the marker, in one call.

### 5. Properties

```bash
# Read all properties
logseq-cli get-properties --name "Page"

# Read single property
logseq-cli get-properties --name "Page" --property status

# Set property. Keys are stored as Logseq reads them back: "Status" becomes
# "status" (noted on stderr); a key Logseq would drop is refused, and
# so are "id" and "custom-id", which Logseq reads as the block's uuid, and
# "title", which would rename the page (use rename-page), and "collapsed",
# which Logseq reads as the block's folded state.
logseq-cli set-property --name "Page" --key status --value Active

# Find pages by property
logseq-cli query-pages-by-property --key type --value Person
```

## Common Gotchas

### 1. No Positional Arguments

Every parameter uses `--flag value` syntax. This is different from git, npm, and most other CLIs.

```bash
# WRONG (will fail)
logseq-cli get-page "My Page"

# CORRECT
logseq-cli get-page --name "My Page"
```

### 2. Journal Page Naming

Logseq uses locale-specific page names for journals. The CLI handles this automatically — just pass `--date YYYY-MM-DD` or omit for today. Never construct journal page names manually.

```bash
# CORRECT: Let the CLI resolve the page name
logseq-cli add-journal-block --date 2026-04-05 --content "Entry"

# ALSO CORRECT: Reference by resolved name
logseq-cli get-page --name "2026-04-05, saturday"

# WRONG: Filesystem date format
logseq-cli get-page --name "2026_04_05"
```

### 3. Block Hierarchy

Content with parent-child relationships must use tab indentation:

```bash
# Tabs for nesting (the CLI handles both tabs and 2-space indentation)
logseq-cli add-journal-content \
  --content "- ## Section\n\t- Child item\n\t\t- Grandchild"
```

Each line is a block, with four exceptions that stay with the block they belong
to, as in Logseq's own files. A `key:: value` line without a bullet goes on the
block above, and so does a `- key:: value` line indented deeper than that
block. So does a `SCHEDULED: <…>` or `DEADLINE: <…>` line, indented or not:
`TODO x` with `SCHEDULED: <2026-09-25 Fri>` under it is one block, a task with
a date. So does a `:LOGBOOK:` drawer, every line from `:LOGBOOK:` to
`:END:`. A `:LOGBOOK:` that no `:END:` closes before the next bullet line is no
drawer but text, as a code fence nothing closes is, and the lines after it are
read as usual. So does a
code block: from a line starting with ```` ``` ```` or
`~~~` to the next such line without a bullet, every line is code, `- ` lines
included, and keeps its indentation. Put the fence on a bullet line to make the
code block a block of its own:

```bash
logseq-cli add-note-content --page "Notes" \
  --content $'- Example\n  ```js\n  run()\n  ```\n- ```sh\n  make\n  ```'
# -> "Example" with the code on it, then a block holding only the sh code
```

```bash
logseq-cli add-note-content --page "Notes" \
  --content $'TODO Send the report\nSCHEDULED: <2026-09-25 Fri>'
# -> one task block with its date, not a task and a block that says SCHEDULED
```

Text the CLI writes as ONE block must come back from the page file as that
block. Logseq's file parser takes a `- ` or `#` line after the first (indented
too) and a code fence nothing closes as block boundaries, and rebuilds the page
the next time it reads the file: the lines become blocks of their own, and an
unclosed fence swallows the blocks after it. So every such write is refused
before anything is written, with the line and the way to write it: flat
`--content`, a JSON `--tree` node, `update-block`, `create-page --content`,
also `copy-block`, `replace-text` and the heading of `--under-heading`. Inside
a closed code block these lines are fine. Write children as indented lines
that start with `- `; then the value is read as a tree, like `--content-file`
above, so every flush line is a block of its own with the four exceptions
(indented lines without `- ` in a value that is not a tree stay text in one
block). Or pass `--content` several times (`add-journal-block`) for blocks
side by side. `--json` gives `{"reason": "splits_into_blocks", "line": N, "kind": ...}`
and a non-zero exit.

A property value (`set-property`, `set-block-property`, `--property`) is one
line: Logseq writes it into the block as `key:: value`, so a line break in it
is refused. A change to part of a block (`replace-text`, `set-todo-status`)
may leave as many such lines as the block had, and change their text, since
Logseq's own editor makes such blocks; it may not add one. `update-block`
replaces the whole text and gets no such pass.

A quote ends at a blank line. `> first`, an empty line, then `second` is one
block, but Logseq shows only the first paragraph as a quote and `second` as
plain text. Nothing is lost, so this is not refused: the write goes through
and says so on stderr with a `Note:`, naming the block and the line. To keep
a paragraph in the quote, start the blank line before it with `>` (a `>` on a
line of its own *after* the blank line does not help). The note comes after
every check that can refuse, so a refusal under `--json` stays one JSON
object. It is given where the caller sends a block's text: `update-block`,
`insert-block`, `add-journal-block`, `create-page --content`. Outline text
(`add-note-content`, `add-journal-content`) puts every line in a block of its
own and has nothing to note; `replace-text` and `set-todo-status` change text
already in the graph, where a note could not tell a quote the change made
from one that was there.

### 4. Destructive Operations

`--dry-run` is available on every write, not only the ones that cascade:
`replace-text`, `update-block`, `remove-block`, `copy-block`, `delete-page`,
`insert-block`, `add-journal-block`, `add-journal-content`, `move-block`,
`set-todo-status`, `set-property`, `remove-property`, `set-block-property`,
`add-block-ref`, `add-note-content`, `rename-page`. Use it first.

On the in-place writes the preview shows the state that would be replaced —
the old marker, the property value about to be overwritten, or (for
`rename-page`) the pages whose `[[links]]` would be rewritten. Every check of
the input still applies under `--dry-run`: `set-block-property` and
`add-block-ref` refuse a uuid no block has either way. The previews of
`delete-page` and `rename-page` fail on a missing page as the real call would,
and `delete-page` also on incoming block refs. `create-page --dry-run` on a
page that exists does not: it reports `would_create: false` and exits 0, since
a preview that failed would look like one that could not run. The confirmation
is not checked either: `delete-page --dry-run` works without `--force`.

```bash
# Preview first
logseq-cli replace-text --page "Page" --find "X" --replace "Y" --dry-run

# Then execute
logseq-cli replace-text --page "Page" --find "X" --replace "Y"
```

`--replace` is written as given. With `--regex` it is a template, as `--find`
is a pattern: `\1` or `\g<name>` inserts a group, and a literal backslash is
doubled.

To relocate a block, prefer `move-block` over `copy-block --remove`: it moves the
block itself, so its UUID and every `((block-ref))` pointing at it survive, and
nothing is deleted.
`--under` makes the block the target's first child, `--before` puts it right in
front of the target, `--after` right behind the target and everything under it.
To move several blocks, repeat `--id`: they stand at the position in the order
given (moving them one by one under the same target reverses them), with one
`--expect-hash` per `--id` in the same order. Every block is checked before the
first move; if a later move fails, the earlier ones stay, and the error names
them in `moved`: read the target and move only the rest.

`remove-block`, `delete-page` and `copy-block --remove` refuse while
`((block-refs))` from elsewhere point into what they would delete, and list
where each one comes from (page, block uuid, target). `--force` does not
override this; `--ignore-refs` does, and only after the refs have been dealt
with or deliberately given up. Refs from inside the deleted set do not count,
except for `copy-block --remove`: the copy carries them under new uuids.

### 5. `id::` in Written Content

An `id::` line inside written content names the UUID that block is meant to
keep — it appears in any outline copied out of a graph where something links to
it. Logseq only honours it when the write asks for it, so by default those ids
are dropped and the blocks land under fresh UUIDs. Every `((uuid))` elsewhere in
the graph that pointed at the originals then dangles, and Logseq rewrites such
references as plain text.

Every command that writes a block's text applies this. `insert-block`
(`--tree` and `--content`), `add-note-content`, `add-journal-block`,
`add-journal-content`, `create-page --content` and the deprecated
`add-journal-entry` remove the `id::` lines from the content and say how many
ids they dropped, on stderr. Text that is nothing but `id::` lines is refused
before anything is written, since nothing would be left to write; one empty
block among others is written, as a copied block that held only its id was
empty. `update-block` keeps the block's own `id::` line,
the one `get-block` returns, so a block read and written back keeps its uuid;
a line naming another uuid is dropped with a note, since it would become this
block's uuid. `copy-block` drops the source's lines without a word: the copy
gets uuids of its own, and refs stay with the original. `replace-text` refuses
a replacement that turns a line into an `id::` line, before any block is
written (`--json`: `{"reason": "id_line", "line": N}`, non-zero exit). A value
with spaces in it (`id:: a b c`) counts as well: Logseq takes it as the uuid.
An `id::` line inside a code block (between two lines that start with
```` ``` ```` or `~~~`) is code, as it is to Logseq, and is written as is. Pass
`--keep-ids` when you are **moving or restoring** an outline (`insert-block`,
`add-note-content`, `add-journal-block`, `add-journal-content`):

```bash
logseq-cli insert-block --child-of UUID --tree-file outline.md --keep-ids
```

Before anything is written, `--keep-ids` refuses four kinds of id: one that is
repeated in the content; a second `id::` line in the same block; one that is
not a valid UUID; and one a block or page still has (the copy case, where two blocks would share one uuid; drop the flag to copy
with new ids, or use `move-block`). An id that survives only as the target of a
`((ref))` elsewhere is restored: that is the restore case, a deleted block
written back from a copy, and the refs resolve again.
`add-journal-block` rejects the flag with `--upsert-heading`, which rewrites a
block that already exists (that block keeps its uuid and, as with
`update-block`, its properties), and with
`--no-preserve`, which joins the lines and turns `id::` into plain text.

A write whose text holds a `((uuid))` also gives the block it points at an
`id::` line, if it has none yet, as Logseq's editor does when a ref is copied.
So the target's file changes too, and `get-block --json` shows `id` in its
`properties`. Left to Logseq, the line lands in column 0 and outside its
database, and the next property write on the target drops it (#95). A ref in
a code block or inline code is code and changes nothing.

### 6. Connection Errors

If Logseq is not running, the CLI will print "Cannot connect to Logseq API" and exit non-zero. Then the graph's files may be read, and only read, until Logseq runs again; do not write to them, since nothing would check the write or protect a reference:

- Journals: `journals/YYYY_MM_DD.md`
- Pages: `pages/Page Name.md`

### 7. Page Aliases

A page name means the page Logseq opens for it: an alias from `alias::` reads
and writes that page, in every command that names a page (Logseq's API does
not resolve it; the CLI does, by Logseq's own rule). Under `--json` a result
that names the page keeps your name in `page` and adds `alias_of` with the
page used, so match results by `page` and use `alias_of` where you need the
page's own name. `get-todos --page` is a substring filter and matches the
text as given.

- An alias two pages claim: refused, `reason: "ambiguous_alias"`, with the
  candidates in `ambiguous`. In a batch `get-page` or `get-backlinks` it is
  reported per name, like a missing page.
- `delete-page` and `rename-page` refuse an alias (`reason: "alias"`)
  and name the page: use its own name.

### 8. A Write Refused or Not Proven

Exit 0 on a write means Logseq has it: each write is proven by Logseq's answer
or by reading back what it changed, so no read is needed to confirm it. The
read reaches Logseq's database; the page's Markdown file follows about 1.8 s
later. A call that wrote through two or more write requests checks again at
its end, by uuid, that what it wrote is still there: Logseq can read a page
file again from disk in the middle of a call and drop what was written since.

A write the CLI refuses, or cannot show Logseq did, exits non-zero. Under
`--json` stderr holds one object with `error` (the message), `reason` and
the fields below. A refusal from a write itself adds `writes_landed`, the
writes of the same call that landed before it; they stay (there is no
rollback). Before it reports, the CLI reads the blocks they left back by
uuid, and the message says how many are still there and names each one that
is gone or changed, or ends with "Nothing was written.". Under `--json` that
is `writes_remaining` (a number), `writes_gone` and `writes_changed` (lists of
`{"uuid", "text"}`, the text cut to 60 characters). When the blocks cannot be
read back, the message says so instead, and the three fields are absent.

| `reason` | Meaning | Fields |
|----------|---------|--------|
| `open_in_editor` | The write would change the block open in Logseq's editor, where someone is typing | `block`, `page`; `copied_id` from `copy-block` |
| `editor_state_unknown` | Logseq's answer to which block is open was not understood. The write was not sent; asked after a multi-block write, its blocks landed and count in `writes_landed` | `answer` |
| `logseq_error` | Logseq threw on the write and answered with an error object | `method`, `logseq_message` |
| `page_exists` | `create-page` on a page that exists, whose properties Logseq would drop | `page` |
| `duplicate_source` | `move-block`: the same block is given twice in `--id` (compared in lower case). Refused before any request and under `--dry-run` too | `ids` (as given) |
| `source_in_source` | `move-block`: one `--id` lies inside another one's subtree, which moves along with it. Refused before any request and under `--dry-run` too; give only the outer block, or move the inner one in a call of its own | `source`, `inside` |
| `expect_hash_count` | `move-block`: `--expect-hash` was given, but not once per `--id`. Refused before any request and under `--dry-run` too; the n-th hash belongs to the n-th `--id` | `ids`, `hashes` (the two counts) |
| `rename_refused` | `rename-page` onto a name another page has (Logseq would merge the two) or an empty one | `old`, `new`, `why` (`exists` or `empty`) |
| `block_changed` | `set-todo-status`, `update-block --expect-hash`, `add-journal-block --upsert-heading --expect-hash`, `replace-text`, `set-property` and `remove-property` (every write that replaces a block's text) read the block again right before writing, and it no longer holds the text they read: someone changed it in between, and the write would have replaced that change. Nothing was written to the block. `copy-block --remove`, `remove-block` and `remove-property` (removing the page's property block) read the block with everything under it again right before the delete, and something under it changed: nothing was removed. For `copy-block` the copy is already written and stays | `block`; `copied_id` from `copy-block` |
| `write_not_verified` | The write does not show in Logseq: not written, or not all of it. Also when the check at the end of a call, or before a removal, could not read back what the call wrote. The balance in the message says what is there | `method`, `target`, `expected`, `got`; `copied_id` from `copy-block` |
| `write_reverted` | Blocks this call wrote and proved are gone or changed: Logseq dropped them, as it does when it reads the page file again from disk. Found when a write's anchor that this call wrote is gone, by the check at the end of a call that wrote through two or more requests, or by the check before a removal (then nothing is removed: `copy-block --remove` keeps its source, a section keeps its old children). Read the page first: a block in `writes_gone` may stand there under a new uuid. Then write only what is missing, read the blocks in `writes_changed` before writing to them again, repeat nothing that is still there, and do not use uuids from output printed before the error | `writes_remaining`, `writes_gone`, `writes_changed`; `copied_id` from `copy-block`; `stand_in` when an empty stand-in block stayed |
| `read_only` | Writes are switched off by `[safety] read_only`, `LOGSEQ_CLI_READ_ONLY` or `--read-only`; every command that writes refuses, `--dry-run` included, before its first request | `source` (list of `config`, `env`, `flag`), `config_path` (`null` when no config file was found) |
| `precondition_required` | A precondition is required and the call gave none: `[safety] require_preconditions`, `LOGSEQ_CLI_REQUIRE_PRECONDITIONS` or `--require-preconditions` is on, and the command got none of the options it takes: `--expect-hash` (`move-block` takes one per `--id`, and a wrong count is `expect_hash_count`; `update-block` takes it too; `set-todo-status` also takes `--expect-marker`; `add-journal-block --upsert-heading` owes it only when it matches a block, otherwise it creates one and owes nothing), or `--expect-tree-hash` for `remove-block` / `delete-block`. Refused before the first request, nothing was written. Also when the call gave one that does not cover what the write removes: `add-journal-block --upsert-heading` with content that has children owes `--expect-tree-hash` whenever it would replace the matched block's children, with or without the switch (`--expect-hash` covers the block alone), and is refused after it has read the block, before any write and under `--dry-run` too | `source` (list of `config`, `env`, `flag`), `config_path` (`null` when no config file was found), `options` |
| `config_error` | The config file cannot be used: it does not parse, `LOGSEQ_CLI_CONFIG` names a file that is not there, or `[safety]` does not check out: a key it does not know, a `[safety]` key outside `[safety]`, a value that is not a boolean, or a `[graph] keep_empty_blocks_last` that is not. A command that writes refuses rather than run without the limits the file may hold. Nothing was sent | none |
| `precondition_failed` | `--expect-hash` / `--expect-marker` (`set-todo-status`, `update-block`, `set-block-property`, `remove-property --id`, `move-block` (one hash per `--id`, each checked before the first move), `copy-block --remove`, `add-journal-block --upsert-heading` when it matches a block: the hash is of that match, not of the `--under-heading` host; with no match the block is created and the precondition is moot), `remove-block --expect-tree-hash` and `add-journal-block --upsert-heading --expect-tree-hash`: the block (for `--expect-tree-hash`: the block or anything under it) is no longer the one the hash was read from, or its marker is not the expected one. Nothing was written. The current hash is not given, on purpose | `expected_hash`, `expected_tree_hash` and/or `expected_marker` (as given), `actual_marker` (`null` for a block without one), `first_line` |
| `block_not_found` | The block the command names does not exist; the placeholder Logseq keeps for a missing ref target counts as none. Also an anchor the caller named that is gone by the time of the write: Logseq answers such a write with null, and the CLI reads the anchor to tell this from a write that did not show | `id`; for `set-todo-status --content` the `content` and `page` searched instead, no `id` |
| `dead_ref` | `set-todo-status --follow-refs`: the chain of refs leads to a block that does not exist | `id` (the missing block), `followed` |
| `ref_cycle` | `set-todo-status --follow-refs`: the chain of refs comes back to a block it passed | `id` (the block met again), `followed` |
| `not_a_task` | `set-todo-status` on a block Logseq reads no marker in, or whose marker is not at the start of the text (after an optional `#` prefix and a space), or that only points to another block and `--follow-refs` is missing | `id`; `points_to` for the pointer case |
| `no_task_matches` | `set-todo-status --content`: blocks match, none is a task; not given with `--follow-refs` | `content`, `page`, `match_count` |
| `heading_in_content` | `--under-heading` with content that holds that heading itself, at any depth: written, it would be a second one on the page. Refused before any write; remove the heading from the content | `heading` |
| `block_refs` | `add-journal-block --upsert-heading`: `((block-refs))` point into the children the upsert would replace, from elsewhere in the graph or from the content itself. Refused before any write and under `--dry-run` too; remove those children first with `remove-block --ignore-refs`, or leave the children out of the content | `refs` (page, block uuid, target per ref) |
| `ambiguous` | `set-todo-status --content`: several blocks match; `add-journal-block --upsert-heading`: several blocks under `--under-heading` match; `--under-heading` on `add-journal-block`, `add-journal-content`, `add-note-content` and `add-block-ref`: several headings match at any depth, the message starts with "Several headings match" and names how to make the page unique. Refused before any write and under `--dry-run` too. Do not get around it with `--top-level`: that writes somewhere else | `matches` (the uuids of all candidates); `content` and `page` for `set-todo-status` |
| `missing_selector` | `set-todo-status` without `--id` and without `--content` plus `--page`; refused before any request | none |

`set-property` and `remove-property --name` check the page themselves and
name `page` and `property` instead.

A connection that fails after writes of the call landed (`connection_refused`,
`timeout`, `bad_response`, `http_error`) adds `writes_landed` too, and the
balance unless Logseq refused the connection. When it
failed between a write and its proof, `unproven_write` names that write: it
may have landed or not. Read the target before retrying; a retry of the whole
command writes again what landed.

An upsert cut off between its writes, after new children landed, names them
in `written_uuids`; a run on a fresh `tree_hash` replaces both the old
children and the new.

`copy-block --remove` whose source was deleted elsewhere during the copy
succeeds (exit 0, `"action": "moved"`) with `"source_gone": true` (`false`
otherwise): the copy is there and the source is gone, which is the move. Do
not remove the copy to clean up: it may be the only version left. If another
call moved the same block at the same time, its copy is there too; check the
target page before removing anything.

`copy-block` adds `copied_id` to every failure after the root of its copy
landed, whatever its `reason`: a refusal, a write not verified, an error
Logseq threw, a connection failure, at the removal too. The message says "The copy is <uuid>.". The copy stays (no rollback), so
repeating `copy-block` makes a second one: read the copy first. When the root
itself failed, there is no `copied_id`, and neither when the root went before
the empty blocks at the end of the page (`keep_empty_blocks_last`) and the
step that proves its place failed: then `writes_landed` says that it landed,
so read the target page before retrying.

On `read_only`: the user switched writes off. Do not retry, do not edit the
config file, unset `LOGSEQ_CLI_READ_ONLY`, change `HOME` or `LOGSEQ_CLI_CONFIG`,
write the Markdown files, or call the HTTP API yourself; each of those goes
around a limit the user set. Tell the user the write was refused and what you
would have written, and stop. `config_error` on a write is the same kind of
stop: the config may hold that limit and cannot be read; report it, do not
remove the file. When you are asked to only read, pass `--read-only` on every
call. [docs/safety.md](docs/safety.md) describes the switch.

On `open_in_editor`: the refused write did not happen; earlier writes of the
same call may have (the message says which are still there). Ask the user to leave the
block, check, then retry. Do not retry in a loop. After `copy-block --remove`
the copy stands (`copied_id`): once the source is free, remove it with
`remove-block` instead of repeating the move.

What counts as changing the open block: a write to it, a removal or a move of
it or of a block above it, a page deletion or a rename of its page, and a
rename of a page it links to. An insert is written while a block is open,
without moving the cursor. An insert whose text holds `((X))` is refused
while X is open in the editor and has no `id::` yet (storing the id would
write into X). A `--keep-ids` write is refused while any block is open.

On `precondition_required`: read the block with `get-block --json` and pass
its `hash` as `--expect-hash` (or the marker you decided on as
`--expect-marker`). An upsert whose content's first block has children owes
`--expect-tree-hash` too: the `tree_hash` of `get-block --id UUID --json`, the
uuid from `get-journal-range --from D --to D --heading U --json` with U the
`--under-heading`. Do not switch the requirement off to get past it; the user
set it. `read_only` is checked first: if both apply, you get `read_only`.

On `precondition_failed`: the block changed after you read it. Read it again
with `get-block --json` and decide again on what it says now. Do not repeat
the same change with the fresh hash: that writes your old decision over the
change that was made. It differs from `block_changed`, which the command finds
itself between its own read and its write.

What a precondition does not catch: a change between the check and the write
(reading and writing are two requests), and a move (the hash sees content, not
position).

To change the same block twice, take the `hash` from the first write's
`--json` output (`update-block`, `set-todo-status`, `set-block-property`,
`remove-property --id`, `add-journal-block --upsert-heading` when it replaced
a block) and pass it as `--expect-hash` to the second; no read in between. It
says what your write left, not that you know the content: read before you
decide on it. It is absent under `--dry-run`, for `set-todo-status`
`unchanged`, when it could not be read, and for `set-block-property` and
`remove-property --id` when the block's text changed while they wrote; take it
with `jq -r '.hash // empty'` and read with `get-block` when that is empty.
`jq -er .hash` stops instead: it exits non-zero on a missing field, and
`set -e` ends the script there.

`add-journal-block --upsert-heading` also carries `tree_hash` when it replaced
the block or left it unchanged: the block with everything under it, read after
the write. When the content's first block has children, they replace the
block's children and the write owes `--expect-tree-hash`, so a script that
refreshes the same block passes the `tree_hash` of one run to the next. The
first one comes from `get-block --id UUID --json` of the matched block, its
uuid from `get-journal-range --heading` with the `--under-heading`. A run that changes nothing reports `status: unchanged`
and writes nothing.

`write_not_verified` can be a false alarm when someone else wrote the block
between the write and the read-back; read the block before retrying.

On `block_changed`: nothing was written to that block, and the change made
elsewhere stands. Read the block again and repeat the command if it still
makes sense. The check narrows the time between reading and writing to one
request; it does not close it.

Not after `copy-block --remove`: there the copy is already written and
stays (`copied_id`), only the source was not removed, because something under
it changed during the copy. Repeating the command makes a second copy. Read
the copy and the source, then either keep the copy and remove the source with
`remove-block`, or remove the copy and move again. After `remove-block` the
block was not removed; read it again and decide.

`replace-text` writes the other blocks when one is refused, and names each
refused block's reason in `failed_reasons` (`{id: reason}`) beside `failed`.

### 9. Changing a Block You Read Earlier

Under `--json`, the blocks of `get-block`, `get-page`, `get-journal-range`,
`find-block` and `get-todos` carry a `hash`, and so do the outputs of the
writes that can chain on it (section 8); `get-block` also carries a
`tree_hash` (not with `--no-children`). The text output shows neither.

When you read a block, decide, and change it later, pass what you read. The
user may have edited the block in Logseq in between, and without a
precondition the write goes through over that edit, even if the user has not
switched `require_preconditions` on. Read with `get-block --json`, then give
its `hash` as `--expect-hash` (for `set-todo-status` the marker you decided
on can be `--expect-marker`; `remove-block` takes `--expect-tree-hash`):

```bash
HASH=$(logseq-cli get-block --id 6650a1b2-0000-4000-8000-000000000001 --json | jq -r .hash)
logseq-cli update-block --id 6650a1b2-0000-4000-8000-000000000001 \
  --content "TODO ship the parser, fixed" --expect-hash "$HASH"
```

On `precondition_failed` read the block again and decide again; see the
section above.

## Environment Variables

Two matter in agent work: `LOGSEQ_TOKEN`, the documented way to pass the
token (`--token` overrides it), and `LOGSEQ_JOURNAL_HEADING`, the default
heading for journal writes. A config setting works like them:
`[graph] keep_empty_blocks_last` (or
`LOGSEQ_CLI_KEEP_EMPTY_BLOCKS_LAST`) makes a write that ends a section go before
the empty blocks that end it, instead of leaving one in front of the entry; it is
off by default, and nothing is overwritten. `LOGSEQ_CLI_READ_ONLY` and `LOGSEQ_CLI_REQUIRE_PRECONDITIONS` switch the two
`[safety]` guards on; they only tighten, and are not yours to unset. Every
variable, with its default, is in
[docs/configuration.md](docs/configuration.md#environment-variables-and-flags).

## Command Summary

Every command with all its options: [docs/commands.md](docs/commands.md).

| Command | Use When |
|---------|----------|
| `add-journal-block` | Single journal entry (recommended) |
| `add-journal-content` | Multi-block hierarchical journal content |
| `add-journal-entry` | Deprecated — use `add-journal-block` |
| `add-note-content` | Append to non-journal pages |
| `get-page` | Read any page (text, JSON, or markdown) |
| `get-block` | Resolve block references `((uuid))` |
| `search-pages` | Find pages by name |
| `smart-query` | Natural language or Datalog queries |
| `get-todos` | List and filter tasks; a task carried forward by `((block-ref))` is found on the day it stands and stays one row |
| `get-backlinks` | Find pages linking to a page |
| `insert-block` | Insert at specific position (after/before/child-of, `--first` for first child); `--keep-ids` preserves `id::` values in `--tree` or `--content` (also on `add-note-content`, `add-journal-block`, `add-journal-content`) |
| `find-block` | Find blocks by content; `--limit N` caps the output (what is withheld goes to stderr); `--with-children` prints the subtree; `--uuid-only` prints bare uuids and fails on no match; `--exactly-one` fails unless exactly one block matches |
| `update-block` | Change one block's content (by `--id` or `--where-content`); its properties are kept, a key `--content` sets takes the new value |
| `set-todo-status` | Change a task's marker (never `replace-text`) |
| `move-block` | Relocate a block, keeping its UUID and refs |
| `copy-block` | Copy a block to another page (new UUID) |
| `remove-block` | Delete a block by UUID |
| `get-journal-range` | Read many journal days in one call |
| `doctor` | Check connectivity, token, API and graph access |
| `replace-text` | Search and replace with dry-run |
| `add-block-ref` | Point a `((block-ref))` at an existing block (journal or page) |
| `rename-page` | Rename a page; Logseq rewrites `[[links]]` graph-wide — preview with `--dry-run` |
| `get-properties` / `set-property` | Read/write page properties |
| `set-block-property` / `remove-property --id` | Read/write properties on a single block |
