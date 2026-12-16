# Contributing to logseq-cli

Thanks for your interest in contributing to logseq-cli!

## Development Setup

```bash
# Clone the repo
git clone https://github.com/muellerei/logseq-cli.git
cd logseq-cli

# Install in editable mode, with pytest and ruff
pip install -e ".[dev]"

# Verify installation
logseq-cli --version
```

Requires Python 3.10+ and a running Logseq Desktop app with the HTTP API enabled (Settings → Features → HTTP APIs server, then start it from the API icon in the toolbar).

## Project Structure

```
logseq-cli/
├── logseq_cli/
│   ├── api.py          # HTTP API client: the methods it may send, the editor gate, the proof of each write
│   ├── blockprops.py   # Property keys and values: what Logseq reads back, what a write keeps
│   ├── blocktext.py    # How Logseq reads a block's lines: code blocks, block boundaries, property, drawer, planning and id:: lines
│   ├── cliinput.py     # What the command line may pass: one value per option, and --content, --content-file and --tree
│   ├── config.py       # Config file discovery, loading and lookup
│   ├── datalog.py      # EDN/datalog query building (value quoting, keywords)
│   ├── dates.py        # Date keywords, journal days, SCHEDULED/DEADLINE timestamps, repeaters, journal title formats
│   ├── group.py        # The click group: global options, API client
│   ├── headings.py     # Compare, find and add a heading on a page; which empty block a heading goes before
│   ├── ids.py          # id:: lines in written text: dropped with a note, or kept by --keep-ids
│   ├── lookup.py       # Blocks by content, backlinks, incoming block refs, page text
│   ├── notes.py        # Notes on stderr, held under --json until the command ends
│   ├── outlinetext.py  # Indented outline text to a block tree, and back
│   ├── output.py       # Results on stdout, failures on stderr, --json
│   ├── pagenames.py    # Which page a name means (an alias as Logseq resolves it), and the name Logseq creates a page under
│   ├── preconditions.py # Does the block still match what the caller read: --expect-hash, --expect-tree-hash, --expect-marker
│   ├── render.py       # Blocks to text; finding and resolving references
│   ├── safety.py       # What keeps a command from writing: [safety] read_only and require_preconditions, the gates every writing command carries
│   ├── sectionwrite.py # What a write into a page section would do: one plan for the preview and the run of add-journal-block, add-journal-content and add-note-content
│   ├── strictinsert.py # Strict Insert: trees and --keep-ids writes land where sent; whether a move is possible; which empty block a write at the end goes before
│   ├── tasks.py        # What a task is: the eleven markers, their states, reading and swapping a marker
│   ├── writerefused.py # The ways a write ends without being done or proven, each with its reason
│   ├── commands/       # One module per group of commands
│   │   ├── pages.py        # create/get/search/rename/delete a page
│   │   ├── blocks.py       # read a block, find blocks
│   │   ├── edit.py         # write, move, copy and remove blocks
│   │   ├── journal.py      # journal entries and ranges
│   │   ├── todos.py        # TODO markers and their references
│   │   ├── properties.py   # page and block properties
│   │   ├── analysis.py     # graph-wide analysis and suggestions
│   │   ├── query.py        # smart-query
│   │   └── meta.py         # init and doctor
│   └── cli.py          # Entry point: imports every command module
├── tests/            # pytest suite: fixtures in conftest.py, the HTTP double in logseq_http_double.py
├── examples/         # Shell scripts for common workflows
├── AGENTS.md         # AI agent reference
├── skills/logseq-cli/SKILL.md  # When an agent reaches for the tool; tests/test_skill.py holds it to the CLI
└── pyproject.toml    # Package config
```

## Making Changes

1. **Read the code first.** Commands live in `logseq_cli/commands/`, one module per group — the tree above says which. Each command is a self-contained function decorated with `@cli.command()`, and it reaches the group through `from logseq_cli.group import cli`.

   A new module has to be added to the import list in `cli.py`, or its commands simply do not exist. `tests/test_command_registry.py` holds every Command Name and fails by name when one goes missing; `docs/adr/0001-explicit-command-registration.md` records why that list is written out rather than discovered by scanning.

2. **Follow existing patterns.** New commands should:
   - Use `@click.option("--page", "--name", ...)` for page parameters (dual alias)
   - Include `--json` output support via the `output()` helper
   - Use `@handle_connection_error` decorator
   - Support `--dry-run` for write operations
   - Be registered with `cls=WriteCommand` (`@cli.command("name", cls=WriteCommand)`)
     if it writes: that mark is what makes the command refuse under
     `[safety] read_only`. `tests/test_read_only.py` fails by comparing the
     commands that carry it with the commands that write
   - Any other `cls=` subclasses `StrictCommand` from `cliinput.py`, as
     `WriteCommand` does: that is what refuses an option given twice.
     `tests/test_repeated_option.py` fails for a registered command that is
     not one
   - A command that reads `--content` as an outline of blocks says so with
     `reads_content_as_outline=True`, so a second `--content` is answered
     with how several blocks go into one call
   - A command that changes a block it read also declares `owes=` on that
     mark, naming the `--expect-*` options it takes.
     `tests/test_precondition_coverage.py` finds such commands by those
     options and fails when one of them skips the check

   A Logseq method the client has not sent before goes into `_METHODS` in
   `api.py` first, a write with its editor rule and its proof: `call()`
   refuses a method that is not listed, and
   `tests/test_api_endpoint_binding.py` fails for a write without both.

3. **Run the test suite, and add to it.**
   ```bash
   python3 -m pytest -q
   ruff check .
   ```
   Most tests replace `LogseqAPI` method by method (`unittest.mock` +
   `CliRunner`); `tests/conftest.py` has a `FakeGraph` for block writes and a
   `PageGraph` that holds whole pages. Neither sees the editor gate or the
   proof of a write: both sit inside the `LogseqAPI` write methods, and a
   method mock replaces them. A test of a write's proof or of the gate uses
   `tests/logseq_http_double.py` instead, which stands in for
   `requests.post` and answers as Logseq was measured to, so the real
   `LogseqAPI` runs in full; `LogseqHttpDouble.installed(monkeypatch, pages,
   modes=...)` sets one up in one call. A new command or flag ships with
   tests: the failure modes that matter here are silent ones, since Logseq
   answers a failed write with HTTP 200 + `null` rather than an error.

   Then check it against a running Logseq instance as well, because the mocks
   encode what we believe the API does:
   ```bash
   export LOGSEQ_TOKEN="your-token"
   logseq-cli your-new-command --help
   logseq-cli your-new-command --dry-run ...
   logseq-cli your-new-command ...
   ```

   **Tests must be able to fail.**

   A test that confirms the fix instead of catching the bug is worth nothing
   and looks like safety. Before trusting one, remove the fix and check that
   the test goes red.

   This is not theory. The test proving that `search-pages` also matches on
   `originalName` first searched for `"Alpha"` — which, after `.lower()`, is
   present in `name` too. It passed while testing nothing, and only removing
   the `originalName` branch showed that: the query still matched. It searches
   for `Q&A / Support` instead, whose ampersand does not survive into the
   slugged `name`, and that one does go red when the branch is removed. The
   fixture never reached a commit in its broken state, which is the point —
   the mutation is what catches this, not review.

   Tests that write to a live graph use throwaway pages with a recognisable
   prefix — `zz-probe-<timestamp>` — and delete them afterwards.

4. **A change is not done when the tests pass.** A new flag ships when it
   appears in:
   - `--help` — the option's own text, and the command epilog if the behaviour
     is not obvious from the flag name
   - the command table in `docs/commands.md`
   - `AGENTS.md`, if it affects a common workflow
   - `CHANGELOG.md` under `## [Unreleased]`

   Both flags added in 0.10.0 went out without the command-table row and the
   `AGENTS.md` entry, and were caught the same evening. Twenty further options
   had never been listed at all. `tests/test_command_reference_documents_options.py` now
   holds the command table against the registry, which covers that row
   and nothing else on this list.

   Relative links and anchors across the Markdown files, after any of those:

   ```bash
   python3 scripts/check-links.py .
   ```

## Design Principles

- **Named parameters only.** No positional arguments. Every parameter uses `--flag value`.
- **Locale-independent.** Weekday/month names are always English, regardless of system locale.
- **Env var fallbacks.** User-configurable defaults via environment variables, not hardcoded values.
- **Graceful degradation.** Connection errors print a clear message and exit non-zero.
- **A numeric option validates its lower bound, before the first read.** Below
  zero nothing here has a meaning, and an accepted nonsense value does not fail
  loudly — it slices from the wrong end or moves a cutoff into the future and
  answers a different question than the one asked. What `0` means differs per
  option — it lifts the cap for `get-backlinks --limit` and `get-todos
  --refs-limit` and is refused everywhere else — and that belongs in the
  option's `--help` text, because that is where the caller looks. Decide it by
  running the command, not by analogy with a neighbouring option:
  `analyze-graph --days 0` reads as "today" and actually puts the cutoff at
  this moment, which can only ever match a page edited in the future.
  `tests/test_numeric_option_bounds.py` derives the list from the command
  registry, so a new option is covered the moment it exists.
- **A rejected value is reported with `fail()`, not `click.BadParameter`.**
  Every command here speaks `--json`, and `fail()` writes an error *object* on
  stderr under that flag, where Click writes a usage dump that no caller can
  parse. This applies to what a command checks itself; the shared parsers
  still raise `BadParameter` (dates in `dates.py`; tree JSON, `--content-file`
  and an empty `--content` in `cliinput.py`; and in `ids.py` the check that
  text is left besides its `id::` lines), and the either/or of `--content`
  and `--content-file` raises `UsageError`, as does an option given twice
  (`StrictCommand` in `cliinput.py`). Those errors come as a usage dump
  rather than a JSON object; that is a known gap in form, not a pattern to
  copy.
- **An error does not choose its exit code.** A command exits 0 when it did
  what it says and non-zero when it did not; the number carries no meaning
  (see [Exit status: done or not done](docs/design.md#exit-status-done-or-not-done-and-no-resume) and ADR 0004). So
  `fail()` is called with its default, never with `exit_code=`. The two
  places that set 2 predate the rule and stay, because changing them would
  change behaviour for nothing; `tests/test_exit_status_rule.py` keeps them
  the only ones. And `0` is never a lie: a call that did not do what it says
  exits non-zero, even when some of its output was already printed.
- **German + English.** `smart-query` keywords support both languages.
- **References name symbols, not line numbers.** A comment pointing at
  `helpers.py:855` outlived its meaning within two commits; the function name
  would not have.

## Reporting Issues

Open an issue on GitHub with:
- What you tried (command + arguments)
- What happened (error message or unexpected output)
- What you expected
- Your Logseq version and OS

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
