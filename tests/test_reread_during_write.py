"""A page Logseq reads again from disk while a call writes to it.

Logseq can read a page file again in the middle of a call (measured, Logseq
0.10.15, by giving the file an older state while a tree was written block by
block): what the call wrote after that state is gone from the graph, blocks
that survive may come back under new uuids, and a write anchored on a block
the call wrote answers ``null``. The call then counted the writes that had
landed and said they remained, named the wrong cause, and could even end with
exit 0 when the next anchor happened to survive.

These tests run the real ``LogseqAPI`` against ``LogseqHttpDouble``: only
there do ``_write`` and the proofs run, and an unknown anchor answers null.
"""
import json

import pytest

from logseq_cli.api import (
    _METHODS, _NO_EXPECTATION, LogseqAPI, Write, WriteNotVerified,
)
from logseq_cli.cli import cli
from logseq_cli.writerefused import Balance, partial_state
from tests.conftest import split_runner
from tests.logseq_http_double import LogseqHttpDouble


@pytest.fixture
def double(monkeypatch):
    return LogseqHttpDouble().install(monkeypatch)


@pytest.fixture
def api(double):
    api = LogseqAPI(token="t")
    api.cache_enabled = False
    return api


# --- the book of what each write left -------------------------------------------

class TestEveryWriteIsDecided:
    def test_each_write_method_leaves_an_expectation_or_says_why_not(self):
        writes = {m.rsplit(".", 1)[-1] for m, k in _METHODS.items() if isinstance(k, Write)}
        expecting = {w for w in writes if hasattr(LogseqAPI, f"_expect_{w}")}
        assert expecting.isdisjoint(_NO_EXPECTATION)
        assert expecting | set(_NO_EXPECTATION) == writes
        assert all(len(why) > 20 for why in _NO_EXPECTATION.values())


class TestTheBook:
    def test_an_insert_expects_its_block_with_the_text_sent(self, double, api):
        double.add_page("Notes", ["first"])
        new = api.insert_block(double.uuid_of("first"), "second", {"sibling": True})
        expected = api.expected[new["uuid"]]
        assert (expected.text, expected.hash, expected.move, expected.gone) == \
            ("second", None, None, False)
        assert api.expecting_writes == 1

    def test_each_request_counts_once_a_batch_too(self, double, api):
        double.add_page("Notes", ["first"])
        uuids = api.insert_batch_block(double.uuid_of("first"),
                                       [{"content": "a", "children": [{"content": "b"}]}],
                                       {"sibling": True})
        assert [api.expected[u].text for u in uuids] == ["a", "b"]
        assert api.expecting_writes == 1
        assert api.writes_landed == 2

    def test_an_update_expects_the_hash_its_proof_read(self, double, api):
        double.add_page("Notes", ["old"])
        uuid = double.uuid_of("old")
        first = api.update_block(uuid, "one")
        assert api.expected[uuid].hash == first
        second = api.update_block(uuid, "two")
        assert api.expected[uuid].hash == second != first
        assert api.expected[uuid].text == "two"
        assert api.expecting_writes == 2

    def test_a_property_write_expects_its_hash(self, double, api):
        double.add_page("Notes", ["text"])
        uuid = double.uuid_of("text")
        got = api.upsert_block_property(uuid, "status", "open", expect="text")
        assert got and api.expected[uuid].hash == got

    def test_a_move_expects_its_place(self, double, api):
        double.add_page("Notes", ["a", "b"])
        a, b = double.uuid_of("a"), double.uuid_of("b")
        api.move_block(a, b, {"children": True})
        assert api.expected[a].move == ("under", b)

    def test_a_removal_expects_the_block_gone_and_is_not_counted(self, double, api):
        double.add_page("Notes", ["a"])
        a = double.uuid_of("a")
        api.remove_block(a, expect_tree=None)
        assert api.expected[a].gone
        assert api.expecting_writes == 0

    def test_removing_a_block_written_here_takes_its_expectation_back(self, double, api):
        double.add_page("Notes", ["first"])
        stand_in = api.insert_block(double.uuid_of("first"), "", {"sibling": True})["uuid"]
        api.insert_batch_block(stand_in, [{"content": "x"}], {"sibling": True})
        api.remove_block(stand_in, expect_tree=None, written_here=True)
        assert stand_in not in api.expected
        assert api.expecting_writes == 1

    def test_pages_leave_no_expectation(self, double, api):
        api.create_page("Fresh")
        assert api.expected == {} and api.expecting_writes == 0

    def test_a_batch_that_landed_in_part_expects_what_landed_with_the_text_read(self, double, api):
        double.add_page("Notes", ["first"])
        double.set_mode("insertBatchBlock", "partial")
        with pytest.raises(WriteNotVerified) as caught:
            api.insert_batch_block(double.uuid_of("first"),
                                   [{"content": "a"}, {"content": "b"}], {"sibling": True})
        assert [text for _, text in caught.value.landed] == ["a"]
        assert [e.text for e in api.expected.values()] == ["a"]
        assert api.expecting_writes == 1


# --- the balance: what the call's blocks hold when read again --------------------

TREE = "- r1\n\t- c1\n- r2\n\t- c2"


def _block_by_block(monkeypatch):
    """A page with an anchor, and a block open on another page: insert-block
    --tree then goes block by block (r1, c1, r2, c2), the path of the
    failure seen in use."""
    double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"], "Other": ["typing"]})
    double.editing = double.uuid_of("typing")
    return double


def _insert_tree(double, *extra):
    return split_runner().invoke(cli, ["--token", "t", "insert-block", "--child-of",
                                       double.uuid_of("anchor"), "--tree", TREE,
                                       "--json", *extra])


class TestBalanceOnFailure:
    def test_all_still_there_only_when_the_query_says_so(self, monkeypatch):
        double = _block_by_block(monkeypatch)
        double.set_mode("insertBlock", "noop", from_call=3)
        r = _insert_tree(double)
        error = json.loads(r.stderr)
        assert error["reason"] == "write_not_verified"
        assert "2 blocks written in this call (no rollback); checked now: all 2 are " \
               "still there." in error["error"]
        assert (error["writes_remaining"], error["writes_gone"], error["writes_changed"]) == \
            (2, [], [])
        assert len([q for q in double.sent("datascriptQuery")
                    if "{:block/parent [:block/uuid]}" in q[0]]) == 1

    @pytest.mark.parametrize("how", ["error", "timeout"])
    def test_a_check_that_cannot_read_says_so_without_a_traceback(self, monkeypatch, how):
        double = _block_by_block(monkeypatch)
        double.set_mode("insertBlock", "noop", from_call=3)
        double.balance_query_fails = how
        r = _insert_tree(double)
        assert r.exit_code == 1
        assert r.exception is None or isinstance(r.exception, SystemExit)
        error = json.loads(r.stderr)
        assert "could not be checked" in error["error"]
        assert "writes_gone" not in error

    def test_a_batch_that_landed_in_part_is_in_the_balance(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]},
                                            modes={"insertBatchBlock": "partial"})
        r = split_runner().invoke(cli, ["--token", "t", "insert-block", "--child-of",
                                        double.uuid_of("anchor"), "--tree", "- a\n- b",
                                        "--json"])
        error = json.loads(r.stderr)
        assert error["writes_remaining"] == 1
        assert "1 block written in this call (no rollback); checked now: it is still there." \
            in error["error"]

    def test_a_stand_in_api_keeps_the_old_text(self):
        assert partial_state(2, None) == \
            "2 earlier write(s) in this call landed and remain (no rollback); check before retrying."


class TestWhatTheBalanceCompares:
    def test_a_block_gone_is_named_with_its_text(self, double, api):
        double.add_page("Notes", ["first"])
        before = double.snapshot()
        new = api.insert_block(double.uuid_of("first"), "written", {"sibling": True})["uuid"]
        double.revert_to(before)
        balance = api.balance()
        assert (balance.written, balance.remaining, balance.gone, balance.changed) == \
            (1, 0, [(new, "written")], [])

    def test_a_changed_block_is_caught_by_its_hash(self, double, api):
        double.add_page("Notes", ["old"])
        uuid = double.uuid_of("old")
        api.update_block(uuid, "mine")
        double.set_content(uuid, "someone typed")
        assert api.balance().changed == [(uuid, "mine")]

    def test_typing_into_a_new_block_is_no_failure(self, double, api):
        double.add_page("Notes", ["first"])
        new = api.insert_block(double.uuid_of("first"), "mine", {"sibling": True})["uuid"]
        double.set_content(new, "mine, and more")
        assert not api.balance().lost

    def test_a_moved_block_away_from_its_place_is_changed(self, double, api):
        double.add_page("Notes", ["a", "b"])
        a, b = double.uuid_of("a"), double.uuid_of("b")
        before = double.snapshot()
        api.move_block(a, b, {"children": True})
        double.revert_to(before)
        assert api.balance().changed == [(a, "")]

    def test_a_moved_block_in_place_is_fine(self, double, api):
        double.add_page("Notes", ["a", "b"])
        a, b = double.uuid_of("a"), double.uuid_of("b")
        api.move_block(a, b, {"before": True})
        assert not api.balance().lost

    def test_a_removed_block_back_again_is_changed(self, double, api):
        double.add_page("Notes", ["a"])
        a = double.uuid_of("a")
        before = double.snapshot()
        api.remove_block(a, expect_tree=None)
        double.revert_to(before)
        balance = api.balance()
        assert balance.changed == [(a, "removed by this call, back again")]
        assert balance.written == 0

    def test_new_uuids_after_a_read_count_as_gone(self, double, api):
        double.add_page("Notes", ["first"])
        new = api.insert_block(double.uuid_of("first"), "written", {"sibling": True})["uuid"]
        double.revert_to(double.snapshot(), new_uuids=True)
        assert api.balance().gone == [(new, "written")]

    def test_the_query_goes_past_the_cache(self, double, api):
        api.cache_enabled = True
        double.add_page("Notes", ["first"])
        new = api.insert_block(double.uuid_of("first"), "written", {"sibling": True})["uuid"]
        assert not api.balance().lost
        double.delete_block(new)
        assert api.balance().gone == [(new, "written")]

    def test_many_blocks_are_asked_for_in_chunks(self, double, api):
        double.add_page("Notes", ["first"])
        api.insert_batch_block(double.uuid_of("first"),
                               [{"content": f"b{i}"} for i in range(250)], {"sibling": True})
        sent = len(double.sent("datascriptQuery"))
        assert api.balance().remaining == 250
        assert len(double.sent("datascriptQuery")) - sent == 3

    def test_the_check_has_its_own_short_limit(self, double, api, monkeypatch):
        double.add_page("Notes", ["first"])
        api.insert_block(double.uuid_of("first"), "x", {"sibling": True})
        api.balance_seconds = 0
        balance = api.balance()
        assert balance.unchecked and "Timeout" in balance.unchecked
        assert api._deadline is None


class TestTheMessage:
    def test_lists_stop_at_ten(self):
        gone = [(f"{i:08d}-0000-4000-8000-000000000000", f"block {i}") for i in range(12)]
        text = partial_state(12, Balance(written=12, remaining=0, gone=gone))
        assert '"block 9"' in text and '"block 10"' not in text
        assert "and 2 more (see --json)" in text

    def test_json_carries_every_block_with_text_cut(self):
        gone = [(f"{i:08d}-0000-4000-8000-000000000000", "x" * 100) for i in range(12)]
        fields = Balance(written=12, remaining=0, gone=gone).fields()
        assert len(fields["writes_gone"]) == 12
        assert len(fields["writes_gone"][0]["text"]) == 60

    def test_gone_advises_to_read_never_to_write_blind(self):
        text = partial_state(2, Balance(written=2, remaining=1, gone=[("u" * 36, "a")]))
        assert "read the page, then write only what is missing" in text
        assert "write again" not in text.replace("before writing again", "")


# --- refusals that came as text without a reason ----------------------------------

MISSING = "5f0c7a8e-1b2d-4c3e-9f4a-6b7c8d9e0f1a"


def _cli(*args):
    return split_runner().invoke(cli, ["--token", "t", *args, "--json"])


class TestEveryRefusalHasAReason:
    def test_insert_under_a_block_that_is_not_there(self, monkeypatch):
        LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]})
        r = _cli("insert-block", "--after", MISSING, "--tree", "- a\n- b", "--keep-ids")
        error = json.loads(r.stderr)
        assert (error["reason"], error["id"]) == ("block_not_found", MISSING)
        assert error["error"].endswith("Nothing was written.")

    @pytest.mark.parametrize("which", ["source", "target"])
    def test_a_move_names_a_missing_block_as_insert_does(self, monkeypatch, which):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["a"]})
        a = double.uuid_of("a")
        src, to = (MISSING, a) if which == "source" else (a, MISSING)
        r = _cli("move-block", "--id", src, "--under", to)
        error = json.loads(r.stderr)
        assert (error["reason"], error["id"]) == ("block_not_found", MISSING)
        assert "Nothing was moved" not in error["error"]

    def test_replace_text_keeps_its_reason_and_adds_the_balance(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["old one", "old two"]},
                                            modes={"updateBlock": "error"}, from_call=2)
        r = _cli("replace-text", "--page", "Notes", "--find", "old", "--replace", "new")
        assert r.exit_code == 1
        assert json.loads(r.stdout)["replacements"] == 1      # the report, first
        error = json.loads(r.stderr)
        assert error["reason"] == "logseq_error"
        assert list(error["failed"]) == [double.uuid_of("old two")]
        assert error["failed_reasons"] == {double.uuid_of("old two"): "logseq_error"}
        assert error["writes_remaining"] == 1 and error["writes_landed"] == 1


# --- an anchor that is gone ------------------------------------------------------

def _read_again(double, *, after: int, before: int, new_uuids=False):
    """Logseq reads the page again before write ``before``, at the state the
    graph had after write ``after``."""
    kept = []
    double.on_write(after, lambda: kept.append(double.snapshot()), phase="after")
    double.on_write(before, lambda: double.revert_to(kept[0], new_uuids=new_uuids))


class TestAnAnchorThatIsGone:
    def test_one_this_call_wrote_is_write_reverted_with_the_balance(self, monkeypatch):
        double = _block_by_block(monkeypatch)
        _read_again(double, after=1, before=4)
        r = _insert_tree(double)
        assert r.exit_code == 1
        error = json.loads(r.stderr)
        assert error["reason"] == "write_reverted"
        assert "this call had written is gone" in error["error"]
        assert error["writes_remaining"] == 1
        assert [g["text"] for g in error["writes_gone"]] == ["c1", "r2"]
        assert "3 blocks written in this call (no rollback); checked now: 1 is still there, " \
               "2 are not found under their uuid" in error["error"]
        assert double.tree("Notes") == [("anchor", [("r1", [])])]

    def test_after_new_uuids_every_block_is_named_and_reading_is_advised(self, monkeypatch):
        double = _block_by_block(monkeypatch)
        _read_again(double, after=1, before=4, new_uuids=True)
        error = json.loads(_insert_tree(double).stderr)
        assert error["reason"] == "write_reverted"
        assert [g["text"] for g in error["writes_gone"]] == ["r1", "c1", "r2"]
        assert "read the page, then write only what is missing" in error["error"]

    def test_one_the_caller_named_is_block_not_found(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]})
        anchor = double.uuid_of("anchor")
        double.on_write(1, lambda: double.delete_block(anchor))
        r = _cli("insert-block", "--child-of", anchor, "--content", "x")
        error = json.loads(r.stderr)
        assert (error["reason"], error["id"]) == ("block_not_found", anchor)
        assert error["writes_landed"] == 0

    def test_an_anchor_still_there_stays_write_not_verified(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]},
                                            modes={"insertBlock": "noop"})
        r = _cli("insert-block", "--child-of", double.uuid_of("anchor"), "--content", "x")
        assert json.loads(r.stderr)["reason"] == "write_not_verified"

    def test_a_move_whose_target_this_call_wrote_is_gone(self, double, api):
        double.add_page("Notes", ["first", "mover"])
        before = double.snapshot()
        target = api.insert_block(double.uuid_of("first"), "target", {"sibling": True})["uuid"]
        double.revert_to(before)
        from logseq_cli.writerefused import WriteReverted
        with pytest.raises(WriteReverted):
            api.move_block(double.uuid_of("mover"), target, {"children": True})


# --- the check at the end of a call -----------------------------------------------

END_CHECK_MESSAGE = "The output above names blocks that are gone or changed; do not use their uuids."


def _balance_queries(double):
    return [q for q in double.sent("datascriptQuery") if "{:block/parent [:block/uuid]}" in q[0]]


class TestTheCheckAtTheEnd:
    def test_a_call_that_ran_through_with_blocks_lost_is_no_success(self, monkeypatch):
        # Read again before r2 is written: its anchor survives, so every write
        # lands and is proven, and c1 is gone. That ended with exit 0.
        double = _block_by_block(monkeypatch)
        _read_again(double, after=1, before=3)
        r = _insert_tree(double)
        assert r.exit_code == 1
        assert r.stdout                       # the output came, and stays
        error = json.loads(r.stderr)
        assert error["reason"] == "write_reverted"
        assert error["error"].startswith(END_CHECK_MESSAGE)
        assert [g["text"] for g in error["writes_gone"]] == ["c1"]

    @pytest.mark.parametrize("how", ["error", "timeout"])
    def test_an_end_check_that_cannot_read_is_no_success(self, monkeypatch, how):
        double = _block_by_block(monkeypatch)
        double.balance_query_fails = how
        r = _insert_tree(double)
        assert r.exit_code == 1
        assert r.exception is None or isinstance(r.exception, SystemExit)
        error = json.loads(r.stderr)
        assert error["reason"] == "write_not_verified"
        assert "could not read back the blocks it wrote" in error["error"]
        assert "writes_gone" not in error

    def test_nothing_lost_runs_as_before_with_one_query(self, monkeypatch):
        double = _block_by_block(monkeypatch)
        r = _insert_tree(double)
        assert r.exit_code == 0, r.stderr
        assert len(_balance_queries(double)) == 1

    @pytest.mark.parametrize("args", [
        ["insert-block", "--child-of", "{anchor}", "--tree", "- a\n- b"],          # one batch
        ["insert-block", "--child-of", "{anchor}", "--content", "a", "--dry-run"],
        ["insert-block", "--page", "Fresh", "--content", "a"],    # createPage, then one write
        ["get-page", "--page", "Notes"],
    ])
    def test_no_query_for_one_write_request_a_dry_run_or_a_read(self, monkeypatch, args):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["anchor"]})
        args = [a.replace("{anchor}", double.uuid_of("anchor")) for a in args]
        r = split_runner().invoke(cli, ["--token", "t", *args])
        assert r.exit_code == 0, r.stderr
        assert _balance_queries(double) == []

    def test_someone_typing_into_a_changed_block_fails_the_call(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["old one", "old two"]})
        one = double.uuid_of("old one")
        double.on_write(2, lambda: double.set_content(one, "typed meanwhile"), phase="after")
        r = _cli("replace-text", "--page", "Notes", "--find", "old", "--replace", "new")
        error = json.loads(r.stderr)
        assert (r.exit_code, error["reason"]) == (1, "write_reverted")
        assert [c["uuid"] for c in error["writes_changed"]] == [one]
        assert error["writes_gone"] == []
        assert "read them before writing again" in error["error"]

    def test_someone_typing_into_a_new_block_is_fine(self, monkeypatch):
        double = _block_by_block(monkeypatch)
        double.on_write(4, lambda: double.set_content(double.uuid_of("r1"), "r1 and more"),
                        phase="after")
        assert _insert_tree(double).exit_code == 0

    def test_a_replacement_undone_by_a_read_fails_the_call(self, monkeypatch):
        # Read again before the third replacement, at the state before the
        # first: the first two are undone, and the third lands and is proven.
        double = LogseqHttpDouble.installed(
            monkeypatch, {"Notes": ["old one", "old two", "old three"]})
        kept = []
        double.on_write(1, lambda: kept.append(double.snapshot()))
        double.on_write(3, lambda: double.revert_to(kept[0]))
        r = _cli("replace-text", "--page", "Notes", "--find", "old", "--replace", "new")
        error = json.loads(r.stderr)
        assert (r.exit_code, error["reason"]) == (1, "write_reverted")
        assert double.uuid_of("old one") in [c["uuid"] for c in error["writes_changed"]]

    def test_copy_block_keeps_where_the_copy_is(self, monkeypatch):
        double = LogseqHttpDouble.installed(
            monkeypatch, {"Notes": [{"content": "root", "children": ["child"]}], "Target": ["t"]})
        # Read again after the child is written, at the state after the root.
        kept = []
        double.on_write(1, lambda: kept.append(double.snapshot()), phase="after")
        double.on_write(2, lambda: double.revert_to(kept[0]), phase="after")
        r = _cli("copy-block", "--id", double.uuid_of("root"), "--to-page", "Target")
        error = json.loads(r.stderr)
        assert error["reason"] == "write_reverted"
        assert error["copied_id"]


# --- a removal only against writes that still stand -------------------------------

class TestRemovalOnlyAgainstWhatStands:
    def test_copy_block_remove_keeps_the_source_when_the_copy_is_gone(self, monkeypatch):
        double = LogseqHttpDouble.installed(
            monkeypatch, {"Notes": [{"content": "source", "children": ["kid"]}],
                          "Target": ["t"]})
        source = double.uuid_of("source")
        kept = []
        double.on_write(1, lambda: kept.append(double.snapshot()))
        double.on_balance_query(lambda: double.revert_to(kept[0]))
        r = _cli("copy-block", "--id", source, "--to-page", "Target", "--remove")
        error = json.loads(r.stderr)
        assert error["reason"] == "write_reverted"
        assert double.uuid_of("source") == source
        assert double.sent("removeBlock") == []

    def test_old_children_stay_when_the_new_ones_are_gone(self, double, api):
        double.add_page("Notes", [{"content": "section", "children": ["old"]}])
        section, old = double.uuid_of("section"), double.uuid_of("old")
        before = double.snapshot()
        api.update_block(section, "section, new text")
        api.insert_block(section, "new", {"sibling": False})
        double.revert_to(before)
        from logseq_cli.writerefused import WriteReverted
        with pytest.raises(WriteReverted):
            api.remove_block(old, expect_tree=None)
        assert double.uuid_of("old") == old

    def test_a_check_before_a_removal_that_cannot_read_removes_nothing(self, double, api):
        double.add_page("Notes", [{"content": "section", "children": ["old"]}])
        section, old = double.uuid_of("section"), double.uuid_of("old")
        api.insert_block(section, "new", {"sibling": False})
        double.balance_query_fails = "error"
        with pytest.raises(WriteNotVerified, match="was not removed"):
            api.remove_block(old, expect_tree=None)
        assert double.uuid_of("old") == old
        assert double.sent("removeBlock") == []

    def test_one_check_per_run_of_writes_not_per_removal(self, double, api):
        double.add_page("Notes", [{"content": "section", "children": ["old 1", "old 2"]}])
        section = double.uuid_of("section")
        api.insert_block(section, "new", {"sibling": False})
        api.remove_block(double.uuid_of("old 1"), expect_tree=None)
        api.remove_block(double.uuid_of("old 2"), expect_tree=None)
        assert len(_balance_queries(double)) == 1

    def test_a_command_that_only_removes_asks_nothing(self, monkeypatch):
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["gone soon"]})
        r = _cli("remove-block", "--id", double.uuid_of("gone soon"))
        assert r.exit_code == 0, r.stderr
        assert _balance_queries(double) == []

    def test_a_stand_in_left_after_a_lost_batch_is_named(self, monkeypatch):
        # An empty page takes a stand-in block, the batch goes beside it, and
        # the stand-in is removed: not when the batch is gone meanwhile.
        double = LogseqHttpDouble.installed(monkeypatch, {"Notes": ["x"], "Empty": []})
        kept = []
        double.on_write(1, lambda: kept.append(double.snapshot()), phase="after")
        double.on_balance_query(lambda: double.revert_to(kept[0]))
        r = _cli("insert-block", "--page", "Empty", "--tree", "- a\n\t- b", "--keep-ids")
        error = json.loads(r.stderr)
        assert error["reason"] == "write_reverted"
        assert error["stand_in"]
        assert error["stand_in"] not in [g["uuid"] for g in error["writes_gone"]]
        assert "stand-in" in error["error"]
