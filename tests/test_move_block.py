"""move-block: structural move, and copy-block --remove no longer risks the source.

Two distinct problems:

1. ``copy-block --remove`` wrote the copy without checking the result. Logseq
   answers a failed write with HTTP 200 + null, so a copy that never landed was
   reported as "Moved 1 block(s)" with exit 0 - and the source was deleted
   anyway. That destroys the block.
2. Even when it works, copy+remove writes a NEW block: the UUID changes and
   every ``((block-ref))`` pointing at the original goes dead. ``moveBlock``
   moves the block itself, so refs survive.

``moveBlock`` answers null for success, for a missing target AND for a refused
move (Logseq declines to move a block into its own subtree by doing nothing), so
every move is verified by re-reading.
"""
import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from logseq_cli.blocktext import tree_hash
from logseq_cli.cli import cli
from tests.conftest import split_runner
from tests.logseq_http_double import LogseqHttpDouble


SRC = "s-uuid"
TGT = "t-uuid"


def _api(*, children_after=None, target_parent=1, src_parent_after=None,
         sibling_order=None):
    """API stand-in for one move.

    ``children_after`` is what the target reports as its children afterwards;
    ``sibling_order`` what the target's parent reports, for the --before case.
    """
    api = MagicMock()
    blocks = {
        SRC: {"uuid": SRC, "content": "SOURCE", "children": [],
              "parent": {"id": src_parent_after if src_parent_after is not None else 9}},
        TGT: {"uuid": TGT, "content": "TARGET", "parent": {"id": target_parent},
              "children": children_after if children_after is not None else []},
        target_parent: {"uuid": "p-uuid", "children": [
            {"uuid": u} for u in (sibling_order or [])]},
    }

    def _get_block(uuid, include_children=True):
        return blocks.get(uuid)

    api.get_block.side_effect = _get_block
    return api


class TestMoveBlock:
    def test_under_moves_and_reports(self):
        api = _api(children_after=[{"uuid": SRC}])
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--under", TGT])
        assert r.exit_code == 0, r.output
        assert "Moved 1 block(s) under" in r.output
        api.move_block.assert_called_once_with(SRC, TGT, {"children": True})

    def test_before_moves_as_sibling(self):
        api = _api(sibling_order=[SRC, TGT])
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--before", TGT])
        assert r.exit_code == 0, r.output
        assert "Moved 1 block(s) before" in r.output
        api.move_block.assert_called_once_with(SRC, TGT, {"before": True})

    def test_missing_target_aborts_before_moving(self):
        api = _api()
        api.get_block.side_effect = lambda uuid, include_children=True: (
            {"uuid": SRC, "content": "x", "children": []} if uuid == SRC else None)
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--under", "nope"])
        assert r.exit_code == 1
        assert "not found" in r.output
        api.move_block.assert_not_called()

    def test_same_block_is_rejected(self):
        api = _api()
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--before", SRC])
        assert r.exit_code == 1
        assert "same block" in r.output
        api.move_block.assert_not_called()

    def test_exactly_one_position_flag(self):
        api = _api()
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            both = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--under", TGT, "--before", TGT])
            neither = CliRunner().invoke(cli, ["move-block", "--id", SRC])
        for r in (both, neither):
            assert r.exit_code == 1
            assert "exactly one of" in r.output
        api.move_block.assert_not_called()

    def test_dry_run_writes_nothing(self):
        api = _api(children_after=[{"uuid": SRC}])
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "move-block", "--id", SRC, "--under", TGT, "--dry-run"])
        assert r.exit_code == 0, r.output
        assert "[DRY RUN]" in r.output
        api.move_block.assert_not_called()


class TestCopyBlockRemoveIsGuarded:
    """Regression: a failed copy must never take the source with it."""

    # Failed copies run against the HTTP double: the real LogseqAPI proves
    # each insert and raises on Logseq's null, which a method mock
    # would never do.
    def _copy_failing(self, monkeypatch, method, source):
        double = LogseqHttpDouble.installed(
            monkeypatch, {"Source": [source], "Target": ["target block"]}, modes={method: "noop"})
        uuid = double.uuid_of(source if isinstance(source, str) else source["content"])
        r = split_runner().invoke(cli, [
            "--token", "t", "copy-block", "--id", uuid, "--to-page", "Target",
            "--remove", "--json"])
        return double, r

    def test_failed_copy_does_not_remove_source(self, monkeypatch):
        double, r = self._copy_failing(monkeypatch, "appendBlockInPage", "IMPORTANT")
        assert r.exit_code == 1
        assert "Moved" not in r.output
        assert json.loads(r.stderr)["reason"] == "write_not_verified"
        assert double.sent("removeBlock") == []
        assert double.tree("Source") == [("IMPORTANT", [])]

    def test_failed_child_copy_does_not_remove_source(self, monkeypatch):
        """The root lands, a child does not: still no removal."""
        double, r = self._copy_failing(monkeypatch, "insertBlock",
                                       {"content": "Head", "children": ["Child"]})
        assert r.exit_code == 1
        error = json.loads(r.stderr)
        assert (error["method"], error["writes_landed"]) == ("insertBlock", 1)
        assert double.sent("removeBlock") == []
        assert double.tree("Source") == [("Head", [("Child", [])])]

    def test_successful_copy_still_removes(self):
        api = MagicMock()
        api.get_block.return_value = {"uuid": SRC, "content": "Head", "children": []}
        api.append_block_in_page.return_value = {"uuid": "new-root"}
        with patch("logseq_cli.group.LogseqAPI", return_value=api):
            r = CliRunner().invoke(cli, [
                "copy-block", "--id", SRC, "--to-page", "Target", "--remove"])
        assert r.exit_code == 0, r.output
        api.remove_block.assert_called_once_with(
            SRC, expect_tree=tree_hash({"uuid": SRC, "content": "Head", "children": []}))


class _Graph:
    """Pages and blocks that answer the way Logseq 0.10.15 was measured to.

    - ``getBlock`` knows blocks only: a page's numeric id answers ``null``,
      although a top-level block reports that very id as its ``parent``.
    - ``getPage`` accepts the numeric id; ``getPageBlocksTree`` wants the name.
    - ``moveBlock`` answers ``null`` always, and does nothing when the target
      lies in the source's own subtree. ``children: true`` makes the block
      the target's first child, ``before: true`` the sibling in front of it,
      anything else the sibling right behind its subtree (measured
      2026-11-14).

    ``_api`` answers ``getBlock`` for any parent id, page or block,
    which is how the top-level failure of #23 got past the suite.
    """

    def __init__(self, pages):
        # pages: {name: [(uuid, [children...]), ...]}, children nest the same way
        self.page_ids = {}
        self.pages = {}
        self.nodes = {}  # uuid -> {"id", "uuid", "page", "children": [uuids]}
        self.next_id = 100
        # As LogseqAPI counts them; a refusal reports the count.
        self.writes_landed = 0
        for name, roots in pages.items():
            pid = self._id()
            self.page_ids[name] = pid
            self.pages[pid] = {"name": name, "children": []}
            for root in roots:
                self._add(root, pid, pid)
        self.moves = []

    def _id(self):
        self.next_id += 1
        return self.next_id

    def _add(self, spec, parent_id, page_id):
        uuid, kids = spec
        node = {"id": self._id(), "uuid": uuid, "page": page_id,
                "parent": parent_id, "children": []}
        self.nodes[uuid] = node
        self._kids(parent_id).append(uuid)
        for kid in kids:
            self._add(kid, node["id"], page_id)

    def _kids(self, parent_id):
        if parent_id in self.pages:
            return self.pages[parent_id]["children"]
        return next(n for n in self.nodes.values() if n["id"] == parent_id)["children"]

    def _subtree(self, uuid):
        out = {uuid}
        for kid in self.nodes[uuid]["children"]:
            out |= self._subtree(kid)
        return out

    def _render(self, uuid, include_children):
        n = self.nodes[uuid]
        block = {"id": n["id"], "uuid": uuid, "content": uuid,
                 "parent": {"id": n["parent"]}, "page": {"id": n["page"]}}
        if include_children:
            block["children"] = [self._render(k, True) for k in n["children"]]
        else:
            block["children"] = [["uuid", k] for k in n["children"]]
        return block

    def get_block(self, ref, include_children=True):
        if isinstance(ref, int):
            uuid = next((u for u, n in self.nodes.items() if n["id"] == ref), None)
        else:
            uuid = ref if ref in self.nodes else None
        return self._render(uuid, include_children) if uuid else None

    def get_page(self, ref):
        pid = ref if isinstance(ref, int) else self.page_ids.get(str(ref).lower())
        page = self.pages.get(pid)
        return {"id": pid, "name": page["name"], "originalName": page["name"]} if page else None

    def get_page_blocks_tree(self, name):
        if not isinstance(name, str):
            return {"error": "Expected string, got: number"}
        pid = self.page_ids.get(name.lower())
        return [self._render(u, True) for u in self.pages[pid]["children"]] if pid else None

    def move_block(self, src, target, options=None):
        self.moves.append((src, target, options))
        if target in self._subtree(src):
            return None  # refused, silently
        node, tgt = self.nodes[src], self.nodes[target]
        self._kids(node["parent"]).remove(src)
        opts = options or {}
        if opts.get("children"):
            tgt["children"].insert(0, src)
            new_parent = tgt["id"]
        else:
            siblings = self._kids(tgt["parent"])
            at = siblings.index(target)
            siblings.insert(at if opts.get("before") else at + 1, src)
            new_parent = tgt["parent"]
        node["parent"] = new_parent
        for u in self._subtree(src):
            self.nodes[u]["page"] = tgt["page"]
        return None

    def order(self, name):
        return list(self.pages[self.page_ids[name]]["children"])


A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"
C = "00000000-0000-4000-8000-00000000000c"
A1 = "00000000-0000-4000-8000-0000000000a1"
X = "00000000-0000-4000-8000-00000000000f"


def _run(graph, *args):
    with patch("logseq_cli.group.LogseqAPI", return_value=graph):
        return CliRunner().invoke(cli, ["move-block", *args])


def _double(pages, *, noop=False, monkeypatch):
    """The real LogseqAPI against the HTTP double, which reads a page the way
    Logseq does (getBlock answers null for a page's id, getPageBlocksTree
    wants the name): the move's proof sits in LogseqAPI.move_block,
    which the stand-ins above replace."""
    # noop: Logseq's null, nothing moved.
    return LogseqHttpDouble.installed(monkeypatch, pages,
                                      modes={"moveBlock": "noop"} if noop else None)


def _move(double, src, flag, target):
    return split_runner().invoke(cli, [
        "--token", "t", "move-block", "--id", double.uuid_of(src), flag,
        double.uuid_of(target), "--json"])


def _not_moved(r):
    assert r.exit_code == 1
    error = json.loads(r.stderr)
    assert (error["reason"], error["method"]) == ("write_not_verified", "moveBlock")
    assert error["writes_landed"] == 0
    return error


class TestTheMoveProvesItself:
    """moveBlock answers null whether it moved or not; the method reads the
    target back."""

    def test_silent_no_op_under_is_reported(self, monkeypatch):
        double = _double({"page a": ["src", "tgt"]}, noop=True, monkeypatch=monkeypatch)
        error = _not_moved(_move(double, "src", "--under", "tgt"))
        assert "first child of block" in error["error"]

    def test_before_requires_source_directly_in_front(self, monkeypatch):
        """Same parent is not enough: a move that did nothing must not pass."""
        double = _double({"page a": ["tgt", "src"]}, noop=True, monkeypatch=monkeypatch)
        error = _not_moved(_move(double, "src", "--before", "tgt"))
        assert "directly before block" in error["error"]

    def test_before_that_did_nothing_across_parents_is_reported(self, monkeypatch):
        """The source sits under another parent than the target: after a
        move that did nothing it is not among the target's siblings at all,
        which fails the proof as a wrong place does."""
        double = _double({"page a": [{"content": "p1", "children": ["src"]},
                                     {"content": "p2", "children": ["tgt"]}]},
                         noop=True, monkeypatch=monkeypatch)
        error = _not_moved(_move(double, "src", "--before", "tgt"))
        assert "directly before block" in error["error"]

    def test_under_counts_the_move(self, monkeypatch):
        double = _double({"page a": ["src", "tgt"]}, monkeypatch=monkeypatch)
        r = _move(double, "src", "--under", "tgt")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("tgt", [("src", [])])]


class TestMoveBeforeTopLevel:
    """#23: a top-level target's parent is its page, which getBlock cannot read."""

    def test_top_level_before_top_level(self, monkeypatch):
        double = _double({"page a": ["a", "b", "c"]}, monkeypatch=monkeypatch)
        r = _move(double, "c", "--before", "a")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("c", []), ("a", []), ("b", [])]

    def test_nested_block_before_top_level(self, monkeypatch):
        double = _double({"page a": [{"content": "a", "children": ["a1"]}, "b"]},
                         monkeypatch=monkeypatch)
        r = _move(double, "a1", "--before", "b")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("a", []), ("a1", []), ("b", [])]

    def test_across_pages_before_top_level(self, monkeypatch):
        double = _double({"page a": ["a", "b"], "page b": ["x"]}, monkeypatch=monkeypatch)
        r = _move(double, "x", "--before", "b")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("a", []), ("x", []), ("b", [])]
        assert double.tree("page b") == []

    def test_top_level_move_that_did_nothing_still_fails(self, monkeypatch):
        """The fix must read the real order, not wave every top-level move through."""
        double = _double({"page a": ["a", "b"]}, noop=True, monkeypatch=monkeypatch)
        _not_moved(_move(double, "b", "--before", "a"))


class TestSubtreeTargetIsRefusedUpFront:
    """Logseq refuses a move into the source's own subtree by doing nothing.

    That is checked before the move, so the message can name the real cause,
    and a failure after the move no longer guesses at it.
    """

    def test_before_own_descendant(self):
        g = _Graph({"page a": [(A, [(B, [])])]})
        r = _run(g, "--id", A, "--before", B)
        assert r.exit_code == 1
        assert "own subtree" in r.output
        assert g.moves == []

    def test_under_own_grandchild(self):
        g = _Graph({"page a": [(A, [(A1, [(B, [])])])]})
        r = _run(g, "--id", A, "--under", B)
        assert r.exit_code == 1
        assert "own subtree" in r.output
        assert g.moves == []

    def test_failure_after_the_move_does_not_name_the_subtree(self, monkeypatch):
        double = _double({"page a": ["a", "b"]}, noop=True, monkeypatch=monkeypatch)
        error = _not_moved(_move(double, "a", "--under", "b"))
        assert "subtree" not in error["error"]


class TestDryRunPredictsTheRefusal:
    """A dry run must not promise a move the real run refuses."""

    def test_subtree_target(self):
        g = _Graph({"page a": [(A, [(B, [])])]})
        r = _run(g, "--id", A, "--before", B, "--dry-run")
        assert r.exit_code == 1
        assert "own subtree" in r.output
        assert "Would move" not in r.output

    def test_missing_target(self):
        g = _Graph({"page a": [(A, [])]})
        r = _run(g, "--id", A, "--under", C, "--dry-run")
        assert r.exit_code == 1
        assert "not found" in r.output
        assert "Would move" not in r.output

    def test_valid_move_is_still_previewed(self):
        g = _Graph({"page a": [(A, []), (B, [])]})
        r = _run(g, "--id", B, "--before", A, "--dry-run")
        assert r.exit_code == 0, r.output
        assert "Would move 1 block(s)" in r.output
        assert g.moves == []


class TestUuidsInCapitals:
    """Logseq's uuids are lower case; one typed in capitals is the same block.

    Logseq moved the block, and the proof, comparing as typed, did not find
    it where it was sent; a target in the block's own subtree, typed in
    capitals, went past the refusal. Uuids with letters: the double's own are
    digits, the same in either case."""

    SRC = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee1"
    DST = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee2"
    KID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeee3"

    def _graph(self, monkeypatch):
        return _double({"Hex Page": [
            {"content": "src block", "uuid": self.SRC,
             "children": [{"content": "kid block", "uuid": self.KID}]},
            {"content": "dst block", "uuid": self.DST},
        ]}, monkeypatch=monkeypatch)

    def _move(self, flag, src, target):
        return split_runner().invoke(cli, ["--token", "t", "move-block", "--id", src,
                                           flag, target, "--json"])

    def test_before(self, monkeypatch):
        double = self._graph(monkeypatch)
        r = self._move("--before", self.DST.upper(), self.SRC.upper())
        assert r.exit_code == 0, r.stderr
        assert [b[0] for b in double.tree("Hex Page")] == ["dst block", "src block"]

    def test_under(self, monkeypatch):
        double = self._graph(monkeypatch)
        r = self._move("--under", self.DST.upper(), self.SRC.upper())
        assert r.exit_code == 0, r.stderr
        assert ("dst block", []) in double.tree("Hex Page")[0][1]

    def test_target_in_own_subtree(self, monkeypatch):
        double = self._graph(monkeypatch)
        r = self._move("--under", self.SRC, self.KID.upper())
        assert r.exit_code == 1
        assert "own subtree" in r.stderr
        assert double.sent("moveBlock") == []

    @pytest.mark.parametrize("flag", ["--under", "--before"])
    def test_same_block_in_two_cases(self, monkeypatch, flag):
        # The source in capitals, the target in lower case: one block, refused
        # by name before anything is sent.
        double = self._graph(monkeypatch)
        r = self._move(flag, self.SRC.upper(), self.SRC)
        assert r.exit_code == 1
        assert "same block" in r.stderr
        assert double.sent("moveBlock") == []


class TestPlacementAsMeasured:
    """Where ``moveBlock`` puts a block, measured against Logseq 0.10.15
    (2026-11-14): ``children: true`` makes it the target's FIRST child,
    collapsed or not; ``before: true`` the sibling in front of the target;
    an empty option map the sibling right behind the target's subtree.

    The fakes once had it otherwise (``children`` appended as the last
    child, ``{}`` nested as the first), and the proof of ``--under`` only
    asked for "among the children", so the suite stayed green either way."""

    def test_page_graph_under_is_first_child(self):
        from tests.conftest import PageGraph
        g = PageGraph({"page a": ["src", {"content": "tgt", "children": ["kid"]}]})
        src, tgt = g.every_uuid()[0], g.every_uuid()[1]
        g.move_block(src, tgt, {"children": True})
        assert g.tree("page a") == [("tgt", [("src", []), ("kid", [])])]

    def test_page_graph_empty_options_is_sibling_after_subtree(self):
        from tests.conftest import PageGraph
        g = PageGraph({"page a": ["src", {"content": "tgt", "children": ["kid"]}, "next"]})
        src, tgt = g.every_uuid()[0], g.every_uuid()[1]
        g.move_block(src, tgt, {})
        assert g.tree("page a") == [("tgt", [("kid", [])]), ("src", []), ("next", [])]

    def test_graph_empty_options_is_sibling_after_subtree(self):
        g = _Graph({"page a": [(A, []), (B, [(A1, [])]), (C, [])]})
        g.move_block(A, B, {})
        assert g.order("page a") == [B, A, C]
        assert g.nodes[B]["children"] == [A1]

    def test_graph_under_is_first_child(self):
        g = _Graph({"page a": [(A, []), (B, [(A1, [])])]})
        g.move_block(A, B, {"children": True})
        assert g.nodes[B]["children"] == [A, A1]

    def test_under_that_lands_last_is_not_verified(self, monkeypatch):
        """``misplace``: the block lands among the children, but last. Before
        the measurement that passed the proof."""
        double = _double({"page a": ["src", {"content": "tgt", "children": ["kid"]}]},
                         monkeypatch=monkeypatch)
        double.set_mode("moveBlock", "misplace")
        error = _not_moved(_move(double, "src", "--under", "tgt"))
        assert "first child of block" in error["error"]
        assert double.tree("page a") == [("tgt", [("kid", []), ("src", [])])]

    def test_under_lands_first_among_existing_children(self, monkeypatch):
        double = _double({"page a": ["src", {"content": "tgt", "children": ["kid"]}]},
                         monkeypatch=monkeypatch)
        r = _move(double, "src", "--under", "tgt")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("tgt", [("src", []), ("kid", [])])]

    def test_empty_options_are_proven_right_after_the_target(self, monkeypatch):
        """No flag reaches ``{}`` yet; the method derives the place from the
        options and proves it."""
        from logseq_cli.api import LogseqAPI
        double = _double({"page a": ["src", {"content": "tgt", "children": ["kid"]}, "next"]},
                         monkeypatch=monkeypatch)
        LogseqAPI(token="t").move_block(double.uuid_of("src"), double.uuid_of("tgt"), {})
        assert double.tree("page a") == [("tgt", [("kid", [])]), ("src", []), ("next", [])]

    def test_empty_options_that_did_nothing_are_not_verified(self, monkeypatch):
        from logseq_cli.api import LogseqAPI
        from logseq_cli.writerefused import WriteNotVerified
        double = _double({"page a": ["src", "tgt"]}, noop=True, monkeypatch=monkeypatch)
        with pytest.raises(WriteNotVerified, match="directly after block"):
            LogseqAPI(token="t").move_block(double.uuid_of("src"), double.uuid_of("tgt"), {})


class TestAfter:
    """``--after X``: the block goes right behind X, as a sibling, behind
    everything under X (measured, Logseq 0.10.15)."""

    def test_after_a_block_without_children(self, monkeypatch):
        double = _double({"page a": ["src", "x", "y"]}, monkeypatch=monkeypatch)
        r = _move(double, "src", "--after", "x")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("x", []), ("src", []), ("y", [])]
        assert json.loads(r.stdout)["position"].startswith("after ")

    def test_after_a_block_with_children_goes_behind_its_subtree(self, monkeypatch):
        double = _double({"page a": ["src", {"content": "x", "children": ["x1"]}, "y"]},
                         monkeypatch=monkeypatch)
        r = _move(double, "src", "--after", "x")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("x", [("x1", [])]), ("src", []), ("y", [])]

    def test_after_that_did_nothing_is_reported(self, monkeypatch):
        double = _double({"page a": ["src", "x"]}, noop=True, monkeypatch=monkeypatch)
        error = _not_moved(_move(double, "src", "--after", "x"))
        assert "directly after block" in error["error"]

    @pytest.mark.parametrize("positions", [
        (), ("--under", "--after"), ("--after", "--before"),
        ("--under", "--before", "--after")])
    def test_none_or_two_positions_name_all_three(self, monkeypatch, positions):
        double = _double({"page a": ["src", "x"]}, monkeypatch=monkeypatch)
        flags = [part for p in positions for part in (p, double.uuid_of("x"))]
        r = split_runner().invoke(cli, ["--token", "t", "move-block", "--id",
                                        double.uuid_of("src"), *flags])
        assert r.exit_code == 1
        for name in ("--under", "--before", "--after"):
            assert name in r.stderr
        assert double.sent("moveBlock") == []


def _move_many(double, sources, flag, target, *extra, json_out=True):
    ids = [part for s in sources for part in ("--id", double.uuid_of(s))]
    return split_runner().invoke(cli, [
        "--token", "t", "move-block", *ids, flag, double.uuid_of(target), *extra,
        *(["--json"] if json_out else [])])


class TestSeveralIdsInTheGivenOrder:
    """Several ``--id``: the blocks stand at the position in the order given,
    in every mode. The first goes to the position, each next one right
    behind the one before."""

    def test_under(self, monkeypatch):
        double = _double({"page a": ["a", "b", "c", {"content": "p", "children": ["p1"]}]},
                         monkeypatch=monkeypatch)
        r = _move_many(double, ["c", "a", "b"], "--under", "p")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("p", [("c", []), ("a", []), ("b", []), ("p1", [])])]

    def test_before(self, monkeypatch):
        double = _double({"page a": ["a", "b", "c", "x", "y"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["c", "a", "b"], "--before", "y")
        assert r.exit_code == 0, r.stderr
        assert [n for n, _ in double.tree("page a")] == ["x", "c", "a", "b", "y"]

    def test_after(self, monkeypatch):
        double = _double({"page a": ["a", "b", "c", "x", "y"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["c", "a", "b"], "--after", "x")
        assert r.exit_code == 0, r.stderr
        assert [n for n, _ in double.tree("page a")] == ["x", "c", "a", "b", "y"]

    def test_a_previous_block_with_children_keeps_them(self, monkeypatch):
        """The next block goes behind the previous one's subtree, not into it."""
        double = _double({"page a": [{"content": "a", "children": ["a1"]}, "b",
                                     {"content": "p", "children": ["p1"]}]},
                         monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "b"], "--under", "p")
        assert r.exit_code == 0, r.stderr
        assert double.tree("page a") == [("p", [("a", [("a1", [])]), ("b", []), ("p1", [])])]

    def test_json_names_every_root_in_order(self, monkeypatch):
        double = _double({"page a": [{"content": "a", "children": ["a1"]}, "b", "x"]},
                         monkeypatch=monkeypatch)
        r = _move_many(double, ["b", "a"], "--after", "x")
        assert r.exit_code == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["source_ids"] == [double.uuid_of("b"), double.uuid_of("a")]
        assert out["blocks"] == 3
        assert out["position"] == f"after {double.uuid_of('x')[:8]}..."
        assert "source_id" not in out

    def test_text_names_the_roots_in_order(self, monkeypatch):
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["b", "a"], "--after", "x", json_out=False)
        assert r.exit_code == 0, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == f"Moved 2 block(s) in 2 roots after {double.uuid_of('x')[:8]}..."
        assert lines[1:] == [f"  uuid: {double.uuid_of('b')}", f"  uuid: {double.uuid_of('a')}"]


class TestOneIdAsBefore:
    def test_json_adds_source_ids_only(self, monkeypatch):
        double = _double({"page a": ["src", "tgt"]}, monkeypatch=monkeypatch)
        r = _move(double, "src", "--under", "tgt")
        out = json.loads(r.stdout)
        assert out == {"action": "move", "blocks": 1,
                       "position": f"under {double.uuid_of('tgt')[:8]}...",
                       "source_id": double.uuid_of("src"),
                       "source_ids": [double.uuid_of("src")]}

    def test_text_is_unchanged(self, monkeypatch):
        double = _double({"page a": ["src", "tgt"]}, monkeypatch=monkeypatch)
        r = split_runner().invoke(cli, ["--token", "t", "move-block", "--id",
                                        double.uuid_of("src"), "--under", double.uuid_of("tgt")])
        assert r.stdout == f"Moved 1 block(s) under {double.uuid_of('tgt')[:8]}...\n"


class TestTheWholeListIsCheckedFirst:
    """Every refusal comes before the first request to a write method, and
    the dry run refuses the same."""

    @pytest.fixture(params=[False, True], ids=["run", "dry-run"])
    def dry(self, request):
        return ["--dry-run"] if request.param else []

    def _refused(self, double, r, reason):
        assert r.exit_code == 1
        assert double.sent("moveBlock") == []
        if reason:
            assert json.loads(r.stderr)["reason"] == reason
        return r

    def test_duplicate_in_another_case(self, monkeypatch, dry):
        double = _double({"page a": ["a", "x"]}, monkeypatch=monkeypatch)
        a = double.uuid_of("a")
        r = split_runner().invoke(cli, ["--token", "t", "move-block", "--id", a,
                                        "--id", a.upper(), "--after", double.uuid_of("x"),
                                        *dry, "--json"])
        self._refused(double, r, "duplicate_source")

    def test_source_inside_another_source(self, monkeypatch, dry):
        double = _double({"page a": [{"content": "a", "children": ["a1"]}, "x"]},
                         monkeypatch=monkeypatch)
        r = _move_many(double, ["a1", "a"], "--after", "x", *dry)
        error = json.loads(self._refused(double, r, "source_in_source").stderr)
        assert (error["source"], error["inside"]) == (double.uuid_of("a1"), double.uuid_of("a"))

    def test_target_in_the_list(self, monkeypatch, dry):
        double = _double({"page a": ["a", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "x"], "--after", "x", *dry)
        self._refused(double, r, None)
        assert "same block" in r.stderr

    def test_target_inside_a_later_source(self, monkeypatch, dry):
        double = _double({"page a": ["a", {"content": "b", "children": ["b1"]}]},
                         monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "b"], "--under", "b1", *dry)
        self._refused(double, r, None)
        assert "own subtree" in r.stderr

    def test_wrong_number_of_hashes(self, monkeypatch, dry):
        from logseq_cli.blocktext import block_hash
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "b"], "--after", "x", "--expect-hash",
                       block_hash("a"), *dry)
        error = json.loads(self._refused(double, r, "expect_hash_count").stderr)
        assert error["ids"] == 2 and error["hashes"] == 1

    def test_second_hash_that_does_not_match(self, monkeypatch, dry):
        from logseq_cli.blocktext import block_hash
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "b"], "--after", "x", "--expect-hash", block_hash("a"),
                       "--expect-hash", block_hash("not b"), *dry)
        self._refused(double, r, "precondition_failed")

    def test_matching_hashes_move(self, monkeypatch):
        from logseq_cli.blocktext import block_hash
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["a", "b"], "--after", "x", "--expect-hash", block_hash("a"),
                       "--expect-hash", block_hash("b"))
        assert r.exit_code == 0, r.stderr
        assert [n for n, _ in double.tree("page a")] == ["x", "a", "b"]


class TestPartialMove:
    def test_what_landed_stays_and_is_named(self, monkeypatch):
        double = _double({"page a": ["a", "b", "c", "x"]}, monkeypatch=monkeypatch)
        double.set_mode("moveBlock", "noop", from_call=2)
        r = _move_many(double, ["a", "b", "c"], "--after", "x")
        assert r.exit_code == 1
        error = json.loads(r.stderr)
        assert error["reason"] == "write_not_verified"
        assert error["writes_landed"] == 1
        assert error["moved"] == [double.uuid_of("a")]
        assert "move only the rest" in error["error"]
        assert [n for n, _ in double.tree("page a")] == ["b", "c", "x", "a"]


class TestDryRunWithSeveral:
    def test_previews_each_root_and_writes_nothing(self, monkeypatch):
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        r = _move_many(double, ["b", "a"], "--after", "x", "--dry-run")
        assert r.exit_code == 0, r.stderr
        out = json.loads(r.stdout)
        assert out["dry_run"] is True and out["blocks"] == 2
        assert out["source_ids"] == [double.uuid_of("b"), double.uuid_of("a")]
        assert double.sent("moveBlock") == []


class TestASourceGoneMidChain:
    """Someone deletes the second block in Logseq after the first move
    landed: the failure is a write that did not show, with what stayed in
    ``moved``, not a "Nothing was moved" from a check run again."""

    def test_the_landed_move_is_named(self, monkeypatch):
        double = _double({"page a": ["a", "b", "x"]}, monkeypatch=monkeypatch)
        b = double.uuid_of("b")
        move = double._handlers["logseq.Editor.moveBlock"]

        def move_then_delete_b(args):
            result = move(args)
            if double._locate(b):
                double._remove_block([b])
            return result

        double._handlers["logseq.Editor.moveBlock"] = move_then_delete_b
        r = _move_many(double, ["a", "b"], "--after", "x")
        assert r.exit_code == 1
        error = json.loads(r.stderr)
        assert error["writes_landed"] == 1
        assert error["moved"] == [double.uuid_of("a")]
        assert "Nothing was moved" not in error["error"]
