"""--under-heading finds a heading at any depth, or refuses (#159).

The writers compared only the blocks at the top of the page. A heading one
level down was not found, and a second one was created at the end of the page
with exit 0. Now one walk over the tree serves every writer and the readers:
one match is taken at any depth, several are refused before any write, since
taking one of them would be a guess. A target that is no heading (``Notes``)
still matches at the top of the page only: a bullet deep in the tree is no
place to write under.
"""
import json
import re
from pathlib import Path

import pytest

from logseq_cli.cli import cli
from logseq_cli.headings import HEADING_LINE, find_headings
from tests.conftest import split_runner
from tests.logseq_http_double import LogseqHttpDouble


DAY = "2026-01-05, Monday"
DATE = ["--date", "2026-01-05"]
NESTED = [{"content": "## Day", "children": [
    {"content": "### Must today", "children": ["old"]}]}]


def _run(args, input=None):
    return split_runner().invoke(cli, ["--token", "t", *args], input=input)


def _double(monkeypatch, pages):
    double = LogseqHttpDouble()
    for name, blocks in pages.items():
        double.add_page(name, blocks)
    double.install(monkeypatch)
    return double


# --- the walk itself ---------------------------------------------------------

def _b(content, *children, uuid=None):
    return {"content": content, "uuid": uuid or content, "children": list(children)}


def test_a_heading_matches_at_any_depth_with_its_depth_and_parent():
    tree = [_b("## Day", _b("### X", uuid="u1")), _b("### X", uuid="u2")]
    found = find_headings(tree, "### X")
    assert [(m.uuid, m.depth, m.parent) for m in found] == [("u1", 1, "## Day"), ("u2", 0, None)]


def test_a_plain_target_matches_at_the_top_only():
    tree = [_b("Notes", uuid="top"), _b("## Day", _b("Notes", uuid="deep"))]
    assert [m.uuid for m in find_headings(tree, "Notes")] == ["top"]


def test_a_heading_target_with_leading_space_is_still_a_heading():
    tree = [_b("## Day", _b("## Log", uuid="deep"))]
    assert [m.uuid for m in find_headings(tree, " ## Log")] == ["deep"]


def test_the_match_ignores_lines_after_the_first():
    tree = [_b("## Day", _b("### X\ncollapsed:: true", uuid="u"))]
    assert [m.uuid for m in find_headings(tree, "### X")] == ["u"]


def test_one_heading_pattern_in_the_package():
    """render and meta took their own pattern for a heading line; they use
    HEADING_LINE now, so the three cannot disagree."""
    assert HEADING_LINE.match("### X") and not HEADING_LINE.match("#tag")
    package = Path(__file__).resolve().parent.parent / "logseq_cli"
    own = [f"{p.name}:{n}" for p in package.rglob("*.py") if p.name != "headings.py"
           for n, line in enumerate(p.read_text().splitlines(), 1)
           if re.search(r"""re\.(compile|sub|match)\(r?["']\^#\+(\[ |\\s)""", line)]
    assert own == []


# --- every writer finds the nested heading -----------------------------------

WRITERS = {
    "add-journal-block flat": (["add-journal-block", *DATE, "--content", "new"], None),
    "add-journal-block tree": (["add-journal-block", *DATE, "--content", "- new\n\t- child"], None),
    "add-journal-content": (["add-journal-content", *DATE, "--content", "new"], None),
    "add-note-content": (["add-note-content", "--page", "Foo", "--content", "new"], None),
    "add-block-ref": (["add-block-ref", "--journal-date", "2026-01-05",
                       "--source-id", "SOURCE"], None),
}


def _pages_for(name, tree):
    page = "Foo" if name == "add-note-content" else DAY
    return page, {page: tree, "Source": [{"content": "the source", "uuid": SOURCE_UUID}]}


SOURCE_UUID = "00000000-0000-4000-8000-0000000000aa"


def _args(name, heading="### Must today"):
    args, _ = WRITERS[name]
    args = [SOURCE_UUID if a == "SOURCE" else a for a in args]
    return [*args, "--under-heading", heading]


@pytest.mark.parametrize("name", WRITERS)
def test_content_goes_under_the_nested_heading(monkeypatch, name):
    page, pages = _pages_for(name, NESTED)
    double = _double(monkeypatch, pages)
    result = _run(_args(name))
    assert result.exit_code == 0, result.output
    tree = double.tree(page)
    assert [t for t, _ in tree if t == "### Must today"] == []   # none created
    under = tree[0][1][0]
    assert under[0] == "### Must today"
    assert len(under[1]) == 2, under                            # "old" and the new block


# --- several matches are refused before any write ----------------------------

AMBIGUOUS = {
    "two at the top": [{"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b1"},
                       {"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b2"}],
    "top and nested": [{"content": "## Day", "children": [
                           {"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b1"}]},
                       {"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b2"}],
    "two nested": [{"content": "## Work", "children": [
                       {"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b1"}]},
                   {"content": "## Home", "children": [
                       {"content": "### X", "uuid": "00000000-0000-4000-8000-0000000000b2"}]}],
}
B1, B2 = "00000000-0000-4000-8000-0000000000b1", "00000000-0000-4000-8000-0000000000b2"


@pytest.mark.parametrize("dry", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize("case", AMBIGUOUS)
@pytest.mark.parametrize("name", WRITERS)
def test_several_matches_are_refused(monkeypatch, name, case, dry):
    page, pages = _pages_for(name, AMBIGUOUS[case])
    double = _double(monkeypatch, pages)
    before = double.tree(page)
    result = _run([*_args(name, "### X"), "--json", *(["--dry-run"] if dry else [])])
    assert result.exit_code != 0, result.output
    error = json.loads(result.stderr)
    assert error["reason"] == "ambiguous"
    assert sorted(error["matches"]) == [B1, B2]
    assert error["error"].startswith("Several headings match")
    assert double.writes() == []
    assert double.tree(page) == before


def test_the_text_names_depth_parent_and_the_way_out(monkeypatch):
    double = _double(monkeypatch, {DAY: AMBIGUOUS["top and nested"]})
    result = _run(["add-journal-block", *DATE, "--under-heading", "### X", "--content", "x"])
    assert result.exit_code != 0
    text = result.stderr
    assert f"{B1}  depth 1  under '## Day'" in text
    assert f"{B2}  at top level" in text
    for way in ("move-block", "remove-block", "get-block --id UUID --json",
                "insert-block --child-of UUID", "Nothing was written."):
        assert way in text
    assert "--top-level" not in text
    assert double.writes() == []


def test_the_default_heading_from_the_environment_is_refused_the_same(monkeypatch):
    monkeypatch.setenv("LOGSEQ_JOURNAL_HEADING", "### X")
    double = _double(monkeypatch, {DAY: AMBIGUOUS["two nested"]})
    result = _run(["add-journal-block", *DATE, "--content", "x", "--json"])
    assert result.exit_code != 0, result.output
    assert json.loads(result.stderr)["reason"] == "ambiguous"
    assert double.writes() == []


def test_control_characters_from_the_graph_are_shown_escaped(monkeypatch):
    tree = [{"content": "## W\x1b[2Jork", "children": [{"content": "### X", "uuid": B1}]},
            {"content": "### X", "uuid": B2}]
    _double(monkeypatch, {DAY: tree})
    result = _run(["add-journal-block", *DATE, "--under-heading", "### X", "--content", "x"])
    assert result.exit_code != 0
    assert "\x1b" not in result.stderr
    assert "\\x1b[2J" in result.stderr


# --- the upsert finds its heading at any depth --------------------------------

def test_an_upsert_under_a_nested_heading_replaces_the_direct_child(monkeypatch):
    tree = [{"content": "## Day", "children": [{"content": "### Must today", "children": [
        "#### Focus", {"content": "other", "children": ["#### Focus"]}]}]}]
    double = _double(monkeypatch, {DAY: tree})
    result = _run(["add-journal-block", *DATE, "--under-heading", "### Must today",
                   "--upsert-heading", "#### Focus", "--content", "- #### Focus\n\t- new"])
    assert result.exit_code == 0, result.output
    assert double.tree(DAY)[0] == ("## Day", [("### Must today", [
        ("#### Focus", [("new", [])]), ("other", [("#### Focus", [])])])])


# --- the readers show every section, and warn --------------------------------

TWO_LOGS = [{"content": "## Work", "children": [{"content": "## Log", "children": ["first"]}]},
            {"content": "## Log", "children": ["second", {"content": "## Log",
                                                         "children": ["inner"]}]}]


def test_get_page_shows_every_section_and_warns(monkeypatch):
    _double(monkeypatch, {"Foo": TWO_LOGS})
    result = _run(["get-page", "--page", "Foo", "--heading", "## Log", "--json"])
    assert result.exit_code == 0, result.output
    blocks = json.loads(result.stdout)["blocks"]
    assert [b["children"][0]["content"] for b in blocks] == ["first", "second"]
    assert "Several headings match '## Log' on 'Foo': 2 sections shown" in result.stderr
    assert "Several" not in result.stdout


def test_get_page_with_one_nested_section_shows_it_without_a_warning(monkeypatch):
    _double(monkeypatch, {"Foo": NESTED})
    result = _run(["get-page", "--page", "Foo", "--heading", "### Must today"])
    assert result.exit_code == 0, result.output
    assert "old" in result.stdout and result.stderr == ""


def test_a_plain_heading_no_longer_matches_a_nested_bullet(monkeypatch):
    _double(monkeypatch, {"Foo": [{"content": "## Work", "children": ["Notes"]}]})
    result = _run(["get-page", "--page", "Foo", "--heading", "Notes"])
    assert result.exit_code != 0


@pytest.mark.parametrize("workers", ["1", "4"])
def test_get_journal_range_warns_per_day_outside_the_json(monkeypatch, workers):
    monkeypatch.setenv("LOGSEQ_CLI_RANGE_WORKERS", workers)
    double = LogseqHttpDouble()
    for day in ("2026-01-05, Monday", "2026-01-06, Tuesday", "2026-01-07, Wednesday"):
        double.add_page(day, TWO_LOGS)
    double.install(monkeypatch)
    result = _run(["get-journal-range", "--from", "2026-01-05", "--to", "2026-01-07",
                   "--heading", "## Log", "--json"])
    assert result.exit_code == 0, result.output
    entries = json.loads(result.stdout)
    assert [len(e["blocks"]) for e in entries] == [2, 2, 2]
    assert all(set(e) <= {"date", "page", "blocks"} for e in entries)
    warnings = [ln for ln in result.stderr.splitlines() if ln.startswith("Several")]
    assert warnings == [f"Several headings match '## Log' on '{d}': 2 sections shown"
                        for d in ("2026-01-05, Monday", "2026-01-06, Tuesday",
                                  "2026-01-07, Wednesday")]


def test_the_warnings_stay_in_the_error_object_when_a_day_fails(monkeypatch):
    """Under --json notes are held, and a failure carries them in its error
    object. A worker in the thread pool has no click context: a note printed
    there went out at once and made stderr no JSON."""
    monkeypatch.setenv("LOGSEQ_CLI_RANGE_WORKERS", "4")
    double = LogseqHttpDouble()
    for day in ("2026-01-05, Monday", "2026-01-06, Tuesday"):
        double.add_page(day, TWO_LOGS)
    read = double._handlers["logseq.Editor.getPageBlocksTree"]

    def failing(*args):
        if "tuesday" in str(args).lower():
            raise RuntimeError("unreadable")
        return read(*args)
    double._handlers["logseq.Editor.getPageBlocksTree"] = failing
    double.install(monkeypatch)
    result = _run(["get-journal-range", "--from", "2026-01-05", "--to", "2026-01-06",
                   "--heading", "## Log", "--json"])
    assert result.exit_code != 0, result.output
    error = json.loads(result.stderr)
    assert error["notes"] == [
        "Several headings match '## Log' on '2026-01-05, Monday': 2 sections shown"]


# --- a heading that is created is reported ------------------------------------

@pytest.mark.parametrize("name", WRITERS)
def test_a_created_heading_is_reported(monkeypatch, name):
    page, pages = _pages_for(name, ["top"])
    _double(monkeypatch, pages)
    result = _run([*_args(name), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)       # stdout is JSON alone
    assert payload["heading_created"] is True
    assert "similar_heading" not in payload
    # A journal is written under the name Logseq keeps for it, in lower case.
    assert f"Created heading '### Must today' on '{page}'.".lower() in result.stderr.lower()


@pytest.mark.parametrize("name", WRITERS)
def test_a_found_heading_is_reported_as_not_created(monkeypatch, name):
    page, pages = _pages_for(name, NESTED)
    _double(monkeypatch, pages)
    result = _run([*_args(name), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["heading_created"] is False
    assert "Created heading" not in result.stderr


def test_a_write_at_the_top_has_no_heading_field(monkeypatch):
    _double(monkeypatch, {DAY: ["top"]})
    result = _run(["add-journal-block", *DATE, "--top-level", "--content", "x", "--json"])
    assert result.exit_code == 0, result.output
    assert "heading_created" not in json.loads(result.stdout)


@pytest.mark.parametrize("name", WRITERS)
def test_the_same_text_at_another_level_is_named(monkeypatch, name):
    page, pages = _pages_for(name, NESTED)
    double = _double(monkeypatch, pages)
    nested = double.uuid_of("### Must today")
    result = _run([*_args(name, "## Must today"), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["heading_created"] is True
    assert payload["similar_heading"] == {"uuid": nested, "content": "### Must today"}
    assert (f"A heading with the same text exists at another level: '### Must today' "
            f"({nested})") in result.stderr


def test_the_preview_names_the_same_text_at_another_level(monkeypatch):
    double = _double(monkeypatch, {DAY: NESTED})
    nested = double.uuid_of("### Must today")
    result = _run(["add-journal-block", *DATE, "--under-heading", "## Must today",
                   "--content", "x", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "heading: ## Must today (would be created)" in result.stdout
    assert f"'### Must today' ({nested})" in result.stdout
    assert double.writes() == []


def test_several_similar_headings_name_the_first_and_count_the_rest(monkeypatch):
    tree = [{"content": "## A", "children": ["### Log"]}, {"content": "## B", "children": ["#### Log"]}]
    double = _double(monkeypatch, {DAY: tree})
    first = double.uuid_of("### Log")
    result = _run(["add-journal-block", *DATE, "--under-heading", "## Log", "--content", "x"])
    assert result.exit_code == 0, result.output
    assert f"'### Log' ({first}) and 1 more" in result.stderr


# --- content that holds the target heading is refused ---------------------------

@pytest.mark.parametrize("content", [
    "## Log", "- ## Log\n\t- x", "- top\n\t- ## Log",
], ids=["flat", "root", "deeper"])
@pytest.mark.parametrize("command", ["add-journal-block", "add-journal-content"])
def test_content_with_the_target_heading_is_refused(monkeypatch, command, content):
    """Written under '## Log', it would be a second '## Log' on the page, and
    the next write under it would be refused as ambiguous."""
    double = _double(monkeypatch, {DAY: [{"content": "## Log", "children": ["old"]}]})
    result = _run([command, *DATE, "--under-heading", "## Log", "--content", content, "--json"])
    assert result.exit_code != 0, result.output
    assert json.loads(result.stderr)["reason"] == "heading_in_content"
    assert double.writes() == []


def test_a_plain_target_in_the_content_is_written(monkeypatch):
    double = _double(monkeypatch, {"Foo": ["Notes"]})
    result = _run(["add-note-content", "--page", "Foo", "--under-heading", "Notes",
                   "--content", "- x\n\t- Notes"])
    assert result.exit_code == 0, result.output
    assert double.tree("Foo")[0] == ("Notes", [("x", [("Notes", [])])])


def test_the_help_example_of_add_journal_content_runs(monkeypatch):
    monkeypatch.setenv("LOGSEQ_JOURNAL_HEADING", "## Log")
    _double(monkeypatch, {DAY: ["top"]})
    help_text = _run(["add-journal-content", "--help"]).output
    example = re.search(r'--content "([^"]*)"', help_text).group(1)
    content = example.replace("\\n", "\n").replace("\\t", "\t")
    result = _run(["add-journal-content", *DATE, "--content", content])
    assert result.exit_code == 0, result.output


# --- the help says it ---------------------------------------------------------

def _help(command):
    result = _run([command, "--help"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())   # Click wraps; the words count


@pytest.mark.parametrize("command", ["add-journal-block", "add-journal-content",
                                     "add-note-content", "add-block-ref"])
def test_the_writers_help_names_the_heading_rule(command):
    text = _help(command)
    for word in ("any depth", "created", "refused"):
        assert word in text, (command, word)


def test_the_upsert_help_names_the_heading_rule():
    text = _help("add-journal-block")
    upsert = text[text.index("--upsert-heading TEXT"):text.index("--expect-hash TEXT")]
    assert "any depth" in upsert and "refused" in upsert


@pytest.mark.parametrize("command", ["get-page", "get-journal-range"])
def test_the_readers_help_names_the_heading_rule(command):
    text = _help(command)
    heading = text[text.index("--heading TEXT"):]
    assert "top level" in heading and "all sections" in heading


def test_the_upsert_preview_names_the_same_text_at_another_level(monkeypatch):
    double = _double(monkeypatch, {DAY: NESTED})
    nested = double.uuid_of("### Must today")
    result = _run(["add-journal-block", *DATE, "--under-heading", "## Must today",
                   "--upsert-heading", "#### Focus", "--content", "#### Focus", "--dry-run",
                   "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["would_create_heading"] is True
    assert payload["similar_heading"]["uuid"] == nested
    assert double.writes() == []


# --- a heading that is empty once normalized is refused before any write -----

@pytest.mark.parametrize("heading", ["   ", "{{renderer :x}}"], ids=["blank", "macro-only"])
@pytest.mark.parametrize("name", WRITERS)
def test_a_heading_with_no_text_is_refused(monkeypatch, name, heading):
    # find_headings matches nothing for an empty target, so without this
    # refusal every run created one more empty "heading" block.
    page, pages = _pages_for(name, NESTED)
    double = _double(monkeypatch, pages)
    result = _run([*_args(name, heading), "--json"])
    assert result.exit_code != 0, result.output
    assert json.loads(result.stderr)["kind"] == "empty_heading"
    assert double.writes() == []
