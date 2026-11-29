# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. You should get an answer within a week.

Only the latest release is supported.

## Scope and design

rc-shepherd starts the official `claude remote-control` command for your own user, on your own machine. It never reads, stores or forwards Claude credentials or session tokens.

- Sessions run with your user's rights. Anyone who can use your Claude account can use them: keep `permission_mode` empty or `auto` unless you understand `bypassPermissions` (which also needs `allow_bypass = true`).
- The state folder (`$XDG_RUNTIME_DIR/rc-shepherd`, or `/tmp/rc-shepherd-<uid>` without it) must be a real folder owned by you; rc-shepherd refuses any other and closes it to other users. The CLI only signals a pid that runs rc-shepherd.
- Commands from the configuration (`on_failure`) run without a shell; the configuration file itself is trusted: protect it like your shell profile.
- `install.sh` installs from this repository (or `--source`), only under your home folder, never with `sudo`. Read it before piping it into a shell, or pin a release with `--ref vX.Y.Z`.
- The service logs the servers' output to your user journal, which can include Remote Control links: do not share those logs.
