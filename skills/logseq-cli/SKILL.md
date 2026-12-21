---
name: logseq-cli
description: Read and change a Logseq graph through the running Logseq app, with the logseq-cli command. Use when the user wants something looked up in, added to or changed in their Logseq notes or journal, or names a Logseq page, a journal date, a block UUID or a ((block ref)).
license: MIT
---

# logseq-cli

`logseq-cli` talks to the Logseq desktop app over its local HTTP API. It
works on file-based (Markdown) graphs; Logseq 2.x DB graphs are not
supported.

## Why the tool and not the Markdown files

A Logseq graph is a folder of Markdown files, but the answers live in
Logseq's database, which the files do not show:

- A page name means what it means in Logseq: most commands follow an alias
  to the page it names, and the ones that would delete, rename or create a
  page refuse an alias rather than guess.
- Backlinks, TODOs across the graph, properties and queries come from the
  database, not from a text search.
- Logseq answers an insert it dropped with HTTP 200 and no block; the tool
  reports that as a failure, and the commands that add blocks print the
  UUIDs they made.

So while Logseq runs, read and write through `logseq-cli`, never the files.
When it is not running, the tool cannot work: the files may be read, as
AGENTS.md describes, but not written to; say that Logseq has to run.

## First: `logseq-cli doctor`

Run it before anything else. It checks Python, the port, the token, the API
and the graph kind, and on failure names the step that is missing (non-zero exit),
for example the token from Logseq's API settings, passed as `LOGSEQ_TOKEN`.

## Habits that prevent damage

- **Name a journal by its date, not by a page name you build.** The journal
  page's name follows the graph's date format, and a writer given a page
  name that does not exist creates that page. The journal writers take
  `--date`, `add-block-ref` takes `--journal-date`, and
  `get-journal-range --from --to` reads them.
- **Preview destructive writes with `--dry-run`**, which every write takes:
  `delete-page`, `remove-block`, `move-block`, `copy-block --remove`,
  `rename-page`, `update-block` and `replace-text` show what they would
  change and write nothing. Deletes also refuse while `((refs))` from
  elsewhere point into the target; `--ignore-refs` overrides that, so name
  the refs to the user first. `move-block --id A --id B --under P` (or `--before`, `--after`) keeps A, B in that order; one by one under P they would reverse. Several blocks go into one call with `insert-block --tree` (one line each) or `add-journal-block --content` repeated; any other option that takes a value goes once, and a second one is refused.
- **Read large pages in parts**: `get-page --outline` lists the headings with
  their UUIDs, `get-page --heading "## X"` returns that section (every one, with a warning, when the page has it twice), and
  `get-page --max-chars N` cuts the output to size and names how to go on (a read over 20000 characters without it says so on stderr).
  `find-block --limit N` caps what is printed.
- **When asked to only read, pass `--read-only`** before the command name: it
  refuses every write, `--dry-run` too, and nothing after it loosens it.
- **Trust the exit status**: 0 means the call did what it says, anything
  else means it did not, and the error says why. Read the error, not the
  number: 1 and 2 carry no meaning. With `--json`, stdout holds only data;
  errors go to stderr, mostly as a JSON object, some as a plain `Error:`
  line. After a write, 0 means the tool has checked that Logseq holds it; a
  read to confirm it adds nothing (a read to see the result's shape is fine).
- **Act on a refused write by its `reason`**:
  - `open_in_editor`: the user is typing in that block. The write did not
    happen; earlier writes of the same call may have, and the message says
    which are still there. Ask the user to leave the block, then retry once (not in a loop).
  - `write_not_verified`, `write_reverted`: read before writing again. The message says which blocks the call wrote are still there and names each one gone or changed (`writes_gone`, `writes_changed`). A gone block may stand under a new uuid after Logseq read the page again: read the page, write only what is missing, and do not use uuids from output printed before the error.
  - `block_changed`, `precondition_failed`: the block changed after it was read; read it again and decide again. `precondition_required`: pass `--expect-hash` (from `get-block --json`) or `--expect-marker`; `remove-block` wants `--expect-tree-hash` (its `tree_hash`), and so does `add-journal-block --upsert-heading` when its content's first block has children (`tree_hash` from `get-block --id UUID --json`). `precondition_failed` is the caller's check (`block_changed` is the command's own re-read): never repeat the same change with a fresh hash. The hash sees content, not position. A write's `--json` output (`update-block`, `set-todo-status`, `set-block-property`, `remove-property --id`, `--upsert-heading` that replaced a block) carries the block's new `hash`: pass it to the next write to that block, no read in between; take it with `jq -r '.hash // empty'` and read with `get-block` when it is empty. It says what the write left, not that you know the content; `set-block-property` and `remove-property --id` leave it out when the block's text changed while they wrote. Pass `--expect-hash` whenever you change a block you read earlier, switch or not. After `copy-block` a failure may name `copied_id`: that copy stays, and repeating the command makes a second one.
  - `rename_refused`, `page_exists`: nothing was written.
  - `read_only`: writes are off on purpose. Do not retry or go around it; tell the user.

  Every reason is listed in AGENTS.md, section "A Write Refused or Not Proven".

## Everything else

`logseq-cli --help` lists the commands and `logseq-cli <command> --help` a
command's options, both for the version installed. The workflows, the JSON
shapes and the rules for block text, ids and properties are in
[AGENTS.md](https://github.com/muellerei/logseq-cli/blob/main/AGENTS.md).
