from pathlib import Path

from rc_shepherd.projects_edit import set_enabled

HOME = Path("/home/u")


def test_appends_new_block_with_home_shorthand():
    text, summary = set_enabled("# my config\n[discovery]\nmode = \"auto\"\n\n\n", HOME / "projects/a", True, HOME)
    assert text == '# my config\n[discovery]\nmode = "auto"\n\n[[project]]\npath = "~/projects/a"\n'
    assert summary == "added [[project]] /home/u/projects/a"


def test_appends_disabled_block_outside_home():
    text, summary = set_enabled("", Path("/srv/x"), False, HOME)
    assert text == '\n[[project]]\npath = "/srv/x"\nenabled = false\n'
    assert summary.endswith("(disabled)")


def test_updates_existing_enabled_line_keeping_comments():
    original = (
        "[[project]]  # main app\n"
        'path = "~/projects/a"\n'
        "  enabled = true   # on\n"
        "\n"
        "[[project]]\n"
        'path = "/srv/b"\n'
    )
    text, summary = set_enabled(original, HOME / "projects/a", False, HOME)
    assert text.splitlines()[2] == "  enabled = false"
    assert "[[project]]  # main app" in text and summary.endswith("enabled = false")


def test_inserts_enabled_in_existing_block_before_next_table():
    original = '[[project]]\npath = "/srv/b"\nspawn = "worktree"\n\n[supervisor]\nstop_timeout = "5s"\n'
    text, _ = set_enabled(original, Path("/srv/b"), False, HOME)
    assert text == ('[[project]]\npath = "/srv/b"\nspawn = "worktree"\nenabled = false\n\n'
                    '[supervisor]\nstop_timeout = "5s"\n')


def test_skips_unparsable_or_foreign_blocks():
    original = (
        "[[project]]\npath = [broken\n"
        "[[project]]\nspawn = \"worktree\"\n"
        "[[project]]\npath = \"relative\"\n"
        "[[project]]\npath = \"/srv/c\"\n"
    )
    text, _ = set_enabled(original, Path("/srv/c"), False, HOME)
    assert text.endswith('path = "/srv/c"\nenabled = false\n')
