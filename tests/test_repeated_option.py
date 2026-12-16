"""An option that takes one value, given twice, is refused before any request.

click keeps the last of two values without a word: ``insert-block --content A
--content B`` wrote B alone and exited 0, and the agent that wanted two blocks
found one missing only when it read the page back. The same held for every
option that takes a value, on every command and on the group, and for a flag
given both ways. The tests walk the registry rather than a hand-made list, so a
command added later is held to the rule without anyone remembering it.

Allowed, and held here too: the same flag twice in the same direction
(``--json --json``, which a wrapper appending ``"$@"`` produces), options with
``multiple=True``, and ``--help``/``--version``, which go first.
"""
import ast
import inspect
import pathlib
from unittest.mock import patch

import click
import pytest

import logseq_cli.cli
from logseq_cli.cli import cli
from logseq_cli.cliinput import StrictCommand
from tests.conftest import mock_api, split_runner

PACKAGE_COMMANDS = pathlib.Path(logseq_cli.cli.__file__).parent / "commands"
U = "6650d3a4-1b2c-4d5e-8f90-0a1b2c3d4e5f"


def _commands():
    """Each registered command once, under its first name (the alias
    ``delete-block`` is the same object as ``remove-block``)."""
    seen, out = set(), []
    for name, cmd in sorted(cli.commands.items()):
        if id(cmd) not in seen:
            seen.add(id(cmd))
            out.append((name, cmd))
    return out


def _options(cmd):
    return [p for p in cmd.params if isinstance(p, click.Option) and not p.hidden]


def _value_options():
    return [(name, p) for name, cmd in _commands() for p in _options(cmd)
            if not p.is_flag and not p.multiple and not p.count and not p.is_eager]


def _flags():
    return [(name, p) for name, cmd in _commands() for p in _options(cmd)
            if p.is_flag and not p.is_eager]


def _run(args):
    """Invoke the CLI with a stand-in API; answer (result, api, constructor)."""
    api = mock_api()
    with patch("logseq_cli.group.LogseqAPI", return_value=api) as constructor:
        result = split_runner().invoke(cli, args)
    return result, api, constructor


def _value(param):
    return ["x"] * param.nargs


def _refused(result, api):
    assert result.exit_code == 2, (result.exit_code, result.output, result.stderr)
    assert api.mock_calls == [], api.mock_calls  # not a single request
    return result.stderr


def test_two_contents_on_insert_block_are_refused_before_any_request():
    result, api, _ = _run(["insert-block", "--child-of", U,
                           "--content", "A", "--content", "B"])
    err = _refused(result, api)
    assert "Error: --content was given 2 times; it takes one value." in err
    assert "To write several blocks, pass them as --tree, one line each." in err


@pytest.mark.parametrize("name,param", _value_options(),
                         ids=lambda v: v if isinstance(v, str) else v.name)
def test_every_value_option_given_twice_is_refused(name, param):
    opt = param.opts[0]
    result, api, _ = _run([name, opt, *_value(param), opt, *_value(param)])
    err = _refused(result, api)
    assert "was given 2 times" in err and opt in err


@pytest.mark.parametrize("name,param", [(n, p) for n, p in _value_options() if len(p.opts) > 1],
                         ids=lambda v: v if isinstance(v, str) else v.name)
def test_a_value_option_under_two_of_its_names_is_refused(name, param):
    first, second = param.opts[:2]
    result, api, _ = _run([name, first, *_value(param), second, *_value(param)])
    err = _refused(result, api)
    assert f"(as {first}, {second})" in err


@pytest.mark.parametrize("name,param", [(n, p) for n, p in _flags() if p.secondary_opts],
                         ids=lambda v: v if isinstance(v, str) else v.name)
def test_a_flag_given_both_ways_is_refused(name, param):
    on, off = param.opts[0], param.secondary_opts[0]
    result, api, _ = _run([name, on, off])
    err = _refused(result, api)
    assert f"was given both ways (as {on}, {off}); give one." in err


def test_page_and_name_together_name_both_spellings():
    result, api, _ = _run(["create-page", "--page", "X", "--name", "Y"])
    err = _refused(result, api)
    assert "--page/--name was given 2 times (as --page, --name); it takes one value." in err


def test_create_and_no_create_name_both_spellings():
    result, api, _ = _run(["add-note-content", "--page", "X", "--content", "a",
                           "--create", "--no-create"])
    err = _refused(result, api)
    assert "--create/--no-create was given both ways (as --create, --no-create); give one." in err


def test_the_value_form_with_equals_counts_too():
    result, api, _ = _run(["insert-block", "--child-of", U, "--content=A", "--content", "B"])
    assert "--content was given 2 times" in _refused(result, api)


@pytest.mark.parametrize("option", [p for p in cli.params if isinstance(p, click.Option)
                                    and not p.is_flag and not p.is_eager],
                         ids=lambda p: p.name)
def test_a_group_option_given_twice_is_refused_before_the_client_is_built(option):
    opt = option.opts[0]
    result, api, constructor = _run([opt, "a", opt, "b", "doctor"])
    _refused(result, api)
    assert constructor.call_count == 0
    assert f"{opt} was given 2 times" in result.stderr


def test_a_subcommand_option_of_the_same_name_does_not_count_at_the_group():
    # The group sees only what comes before the command's name.
    result, _, _ = _run(["--token", "a", "insert-block", "--help"])
    assert result.exit_code == 0, result.stderr


def test_every_registered_command_is_strict():
    loose = [name for name, cmd in cli.commands.items() if not isinstance(cmd, StrictCommand)]
    assert loose == []


@pytest.mark.parametrize("args", [
    ["add-journal-block", "--content", "a", "--content", "b", "--dry-run"],
    ["add-journal-block", "--content", "a", "--property", "k=v", "--property", "j=w", "--dry-run"],
])
def test_repeatable_options_stay_repeatable(args):
    result, _, _ = _run(args)
    assert "was given" not in result.stderr


def test_move_block_id_stays_repeatable():
    param = next(p for p in cli.commands["move-block"].params if p.name == "block_ids")
    assert param.multiple
    result, _, _ = _run(["move-block", "--id", "a", "--id", "b", "--under", U])
    assert "was given" not in result.stderr


@pytest.mark.parametrize("args,shows", [
    (["insert-block", "--content", "a", "--help", "--content", "b"], "Usage:"),
    (["insert-block", "--help", "--help"], "Usage:"),
    (["--help", "--help"], "Usage:"),
    (["--version", "--version"], "logseq-cli"),
])
def test_help_and_version_go_first(args, shows):
    result, _, _ = _run(args)
    assert result.exit_code == 0, result.stderr
    assert shows in result.output


@pytest.mark.parametrize("name,param", _flags(),
                         ids=lambda v: v if isinstance(v, str) else v.name)
def test_the_same_flag_twice_in_the_same_direction_is_allowed(name, param):
    for opt in (*param.opts[:1], *param.secondary_opts[:1]):
        result, _, _ = _run([name, opt, opt])
        # The call may still fail later (a required option is missing); this
        # check must not be the reason.
        assert "was given" not in result.stderr, (opt, result.stderr)


def test_get_todos_json_twice_runs_like_once():
    once, _, _ = _run(["get-todos", "--json"])
    twice, _, _ = _run(["get-todos", "--json", "--json"])
    assert (twice.exit_code, twice.output) == (once.exit_code, once.output)


def test_a_value_beside_the_content_file_names_only_content():
    result, api, _ = _run(["insert-block", "--child-of", U, "--content-file", "f",
                           "--content", "a", "--content", "b"])
    err = _refused(result, api)
    assert "--content was given 2 times;" in err
    assert "--content-file" not in err


def test_the_count_comes_from_the_parser_not_from_the_text():
    # The first --content takes the word "--content" as its value.
    result, api, _ = _run(["insert-block", "--child-of", U,
                           "--content", "--content", "--content", "x"])
    assert "--content was given 2 times;" in _refused(result, api)


def test_after_a_double_dash_nothing_is_an_option():
    result, _, _ = _run(["insert-block", "--child-of", U, "--content", "a", "--", "--content", "b"])
    assert "was given" not in result.stderr


def test_shell_completion_is_left_alone():
    cmd = cli.commands["insert-block"]
    ctx = cmd.make_context("insert-block", ["--content", "a", "--content", "b"],
                           resilient_parsing=True)
    assert ctx.params["content"] == "b"


# --- the sentence on how to write several blocks --------------------------------

@pytest.mark.parametrize("name,base,hint", [
    ("insert-block", ["--child-of", U], "To write several blocks, pass them as --tree, one line each."),
    ("add-note-content", ["--page", "X"], 'Put several blocks into one --content, one "- " line each.'),
    ("add-journal-content", [], 'Put several blocks into one --content, one "- " line each.'),
    ("update-block", ["--id", U], None),
])
def test_two_contents_say_how_several_blocks_go(name, base, hint):
    result, api, _ = _run([name, *base, "--content", "a", "--content", "b"])
    err = _refused(result, api)
    first_line = err.strip().splitlines()[-1]
    assert first_line.startswith("Error: --content was given 2 times; it takes one value.")
    if hint is None:
        assert first_line == "Error: --content was given 2 times; it takes one value."
    else:
        assert first_line.endswith(hint)


def test_the_hint_is_not_given_for_another_option():
    result, api, _ = _run(["insert-block", "--after", U, "--after", U, "--content", "a"])
    assert "several blocks" not in _refused(result, api)


def _outline_readers():
    """Names of the command callbacks that read text with parse_hierarchical_content.

    Fails when the call sits in a helper rather than a callback: the mark is
    then no longer checkable this way and the test has to follow the helper.
    """
    callbacks = {inspect.unwrap(cmd.callback).__name__: name for name, cmd in _commands()}
    readers, strays = set(), []
    for path in sorted(PACKAGE_COMMANDS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in tree.body:
            if not isinstance(func, ast.FunctionDef):
                continue
            calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)
                     and getattr(n.func, "id", None) == "parse_hierarchical_content"]
            if not calls:
                continue
            if func.name in callbacks:
                readers.add(callbacks[func.name])
            else:
                strays.append(f"{path.name}:{func.name}")
    assert strays == [], strays
    return readers


def test_the_outline_mark_matches_the_commands_that_read_content_as_an_outline():
    def has_tree(cmd):
        return any("--tree" in p.opts for p in cmd.params)

    def content_repeats(cmd):
        return any(p.name in ("content", "contents") and "--content" in p.opts and p.multiple
                   for p in cmd.params)

    expected = {name for name in _outline_readers()
                if not has_tree(cli.commands[name]) and not content_repeats(cli.commands[name])}
    marked = {name for name, cmd in _commands() if getattr(cmd, "reads_content_as_outline", False)}
    assert marked == expected
    assert expected == {"add-journal-content", "add-note-content"}
