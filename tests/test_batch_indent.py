"""A tree written in one call keeps the indented lines of its blocks.

Logseq's insertBatchBlock takes up to two leading whitespace characters off
every line of a block after its first, at any depth and place, whether
``keepUUID`` is set or not (measured, Logseq 0.10.15, 2026-12-16).
insertBlock and appendBlockInPage keep them. Two real write sessions broke
on it: a JSON code block and a shell heredoc in a child block lost their
indentation, the proof said ``write_not_verified``, and the blocks written so
far stayed.

``LogseqAPI.insert_batch_block`` therefore sends every such line two spaces
deeper and still proves the text as given. Lines without leading whitespace
go as they are: Logseq takes nothing off them, so a Logseq that stops
outdenting fails only the blocks that fail today.

These tests run the real API against ``LogseqHttpDouble``, which outdents
like Logseq; only there do the proof and the balance run.
"""
import json

import pytest

from logseq_cli.api import LogseqAPI
from logseq_cli.cli import cli
from logseq_cli.writerefused import WriteNotVerified
from tests.conftest import split_runner
from tests.logseq_http_double import LogseqHttpDouble

ID = "6a1b2c3d-0000-4000-8000-00000000a001"
ID2 = "6a1b2c3d-0000-4000-8000-00000000a002"

CODE = "kid\n```yaml\na:\n  b: 1\n    c: 2\n\tt: 3\n\n  d: 4\n```"
LINES = "plain\n one\n   three\nflush"
CAUSE = "Logseq no longer takes"


@pytest.fixture
def double(monkeypatch):
    return LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]})


@pytest.fixture
def api(double):
    api = LogseqAPI(token="t")
    api.cache_enabled = False
    return api


def _page(double, name="Notes"):
    return [n["content"] for n in double._walk(double._require_page(name)["blocks"])]


def _insert(double, tmp_path, tree, *where, keep_ids=False):
    f = tmp_path / "tree.json"
    f.write_text(json.dumps(tree), encoding="utf-8")
    args = ["--token", "t", "insert-block", *where, "--tree-file", str(f)]
    if keep_ids:
        args.append("--keep-ids")
    return split_runner().invoke(cli, args)


class TestIndentedLinesArrive:
    def test_a_child_with_indented_code_lands_as_given(self, double, tmp_path):
        r = _insert(double, tmp_path,
                    [{"content": "protocol", "children": [{"content": CODE}]}],
                    "--child-of", double.uuid_of("anchor"))
        assert r.exit_code == 0, r.stderr
        assert _page(double) == ["anchor", "protocol", CODE]
        assert len(double.sent("insertBatchBlock")) == 1

    def test_two_roots_with_one_and_three_spaces_land_as_given(self, double, tmp_path):
        r = _insert(double, tmp_path, [{"content": CODE}, {"content": LINES}],
                    "--child-of", double.uuid_of("anchor"))
        assert r.exit_code == 0, r.stderr
        assert _page(double) == ["anchor", CODE, LINES]

    def test_keep_ids_under_a_block_keeps_text_and_ids(self, double, tmp_path):
        first = f"done\ncollapsed:: true\nid:: {ID}\n```\n  x = 1\n```"
        second = f"TODO next\nSCHEDULED: <2026-12-17 Thu>\nid:: {ID2}\n  indented"
        r = _insert(double, tmp_path,
                    [{"content": first, "children": [{"content": second}]}],
                    "--child-of", double.uuid_of("anchor"), keep_ids=True)
        assert r.exit_code == 0, r.stderr
        assert (double.content_of(ID), double.content_of(ID2)) == (first, second)

    def test_keep_ids_at_the_top_of_a_page(self, double, tmp_path):
        text = f"root\nid:: {ID}\n  indented\n\tand a tab"
        r = _insert(double, tmp_path, [{"content": text}], "--page", "Notes", keep_ids=True)
        assert r.exit_code == 0, r.stderr
        assert double.content_of(ID) == text

    def test_keep_ids_restores_a_placeholder_with_its_indentation(self, double, tmp_path):
        # #31: only the batch takes the uuid a ((ref)) still holds.
        double.placeholders[ID] = 999
        text = f"restored\nid:: {ID}\n  indented"
        r = _insert(double, tmp_path, [{"content": text}],
                    "--child-of", double.uuid_of("anchor"), keep_ids=True)
        assert r.exit_code == 0, r.stderr
        assert double.content_of(ID) == text
        assert ID not in double.placeholders


class TestWhatIsSent:
    def test_flush_and_empty_lines_are_sent_as_given(self, double, api):
        text = f"x\nid:: {ID}\n\nflush"
        api.insert_batch_block(double.uuid_of("anchor"), [{"content": text}],
                               {"sibling": False, "keepUUID": True})
        assert double.sent("insertBatchBlock")[0][1] == [{"content": text}]

    def test_only_lines_that_start_with_whitespace_go_deeper(self, double, api):
        api.insert_batch_block(double.uuid_of("anchor"),
                               [{"content": "a\n b\nc\n\td", "children": [{"content": "e\n  f"}]}],
                               {"sibling": False})
        assert double.sent("insertBatchBlock")[0][1] == [
            {"content": "a\n   b\nc\n  \td", "children": [{"content": "e\n    f"}]}]

    def test_the_tree_given_is_not_changed(self, double, api):
        tree = [{"content": "a\n  b"}]
        api.insert_batch_block(double.uuid_of("anchor"), tree, {"sibling": False})
        assert tree == [{"content": "a\n  b"}]

    def test_a_batch_block_gone_at_the_end_is_named_with_the_text_given(self, double, api):
        # Two write requests, then Logseq drops the batch's block: the check at
        # the end names it with the text the caller gave, not the one sent.
        parent = api.insert_block(double.uuid_of("anchor"), "p", {"sibling": False})["uuid"]
        [kid] = api.insert_batch_block(parent, [{"content": CODE}], {"sibling": False})
        double.delete_block(kid)
        assert api.balance().gone == [(kid, CODE)]


class TestALogseqThatStopsOutdenting:
    def test_the_error_names_the_likely_cause(self, double, api):
        double.set_mode("insertBatchBlock", "no_outdent")
        with pytest.raises(WriteNotVerified) as e:
            api.insert_batch_block(double.uuid_of("anchor"),
                                   [{"content": "p"}, {"content": CODE}], {"sibling": False})
        assert CAUSE in str(e.value)

    def test_a_tree_without_indented_lines_still_passes(self, double, api):
        double.set_mode("insertBatchBlock", "no_outdent")
        api.insert_batch_block(double.uuid_of("anchor"),
                               [{"content": "p"}, {"content": f"x\nid:: {ID}\nflush"}],
                               {"sibling": False, "keepUUID": True})
        assert double.content_of(ID) == f"x\nid:: {ID}\nflush"

    @pytest.mark.parametrize("text", [CODE, "one line", "two\nflush lines"])
    def test_another_difference_has_no_cause_sentence(self, double, api, text):
        def edit():
            for n in double._walk(double._require_page("Notes")["blocks"]):
                if n["content"] != "anchor":
                    n["content"] = "changed by someone"
        double.on_write(1, edit, phase="after")
        with pytest.raises(WriteNotVerified) as e:
            api.insert_batch_block(double.uuid_of("anchor"), [{"content": text}],
                                   {"sibling": False})
        assert CAUSE not in str(e.value)
