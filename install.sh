#!/bin/sh
# rc-shepherd installer for Linux (systemd user service).
#
#   curl -fsSL https://raw.githubusercontent.com/herbalizer404/rc-shepherd/main/install.sh | sh
#   sh install.sh [--yes] [--no-service] [--ref REF] [--source SPEC]
#   sh install.sh --uninstall [--purge] [--yes]
#
# It installs rc-shepherd into its own virtual environment, links the command
# into ~/.local/bin, installs bash completion, then offers to install (or
# restart) the user service. Read it before piping it into a shell.
set -eu

REPO_URL="https://github.com/herbalizer404/rc-shepherd"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_DIR/rc-shepherd"
VENV="$APP_DIR/venv"
BIN_DIR="${RC_SHEPHERD_BIN_DIR:-$HOME/.local/bin}"
COMPLETION_FILE="$DATA_DIR/bash-completion/completions/rc-shepherd"
UNIT_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/rc-shepherd.service"
UNIT_NAME="rc-shepherd.service"
# Test hooks: where answers are read and how "am I inside the service" is detected.
TTY="${RC_SHEPHERD_TTY:-/dev/tty}"
CGROUP_FILE="${RC_SHEPHERD_CGROUP:-/proc/self/cgroup}"

ASSUME_YES=0
SERVICE=1
UNINSTALL=0
PURGE=0
REF="${RC_SHEPHERD_REF:-main}"
SOURCE="${RC_SHEPHERD_SOURCE:-}"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
Usage: install.sh [options]

  --yes             answer yes to every question (install or restart the service)
  --no-service      do not install or restart the systemd user service
  --ref REF         git branch or tag to install (default: main)
  --source SPEC     pip requirement to install instead, e.g. a local checkout,
                    a wheel or git+ssh://git@github.com/herbalizer404/rc-shepherd.git
  --uninstall       remove the service, the command and its virtual environment
  --purge           with --uninstall: also remove the configuration and state
  -h, --help        show this help

Environment: RC_SHEPHERD_SOURCE, RC_SHEPHERD_REF, RC_SHEPHERD_PYTHON,
RC_SHEPHERD_BIN_DIR, XDG_DATA_HOME, XDG_CONFIG_HOME.
EOF
}

# Everything runs from main, called on the last line: if the download stops halfway
# through `curl | sh`, the shell never reaches the call and nothing is executed.
main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --yes|-y) ASSUME_YES=1 ;;
            --no-service) SERVICE=0 ;;
            --ref) [ $# -ge 2 ] || die "--ref needs a value"; REF="$2"; shift ;;
            --source) [ $# -ge 2 ] || die "--source needs a value"; SOURCE="$2"; shift ;;
            --uninstall) UNINSTALL=1 ;;
            --purge) PURGE=1 ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
        shift
    done

    # ask QUESTION DEFAULT(y|n): reads the answer from the terminal, even under `curl | sh`.
    ask() {
        if [ "$ASSUME_YES" = 1 ]; then
            return 0
        fi
        if ! (: <"$TTY") 2>/dev/null; then
            return 1
        fi
        if [ "$2" = y ]; then hint="[Y/n]"; else hint="[y/N]"; fi
        printf '%s %s ' "$1" "$hint" >&2
        read -r answer <"$TTY" || answer=""
        case "$answer" in
            [Yy]|[Yy][Ee][Ss]) return 0 ;;
            "") [ "$2" = y ] ;;
            *) return 1 ;;
        esac
    }

    inside_unit() {
        grep -q "/$UNIT_NAME" "$CGROUP_FILE" 2>/dev/null
    }

    [ "$(uname -s)" = Linux ] || die "rc-shepherd supports Linux only (systemd user services and /proc)"
    [ -n "${HOME:-}" ] || die "HOME is not set"

    # -- uninstall ----------------------------------------------------------------
    if [ "$UNINSTALL" = 1 ]; then
        if [ -f "$UNIT_FILE" ] && [ -x "$VENV/bin/rc-shepherd" ]; then
            if [ "$PURGE" = 1 ]; then
                ask "Remove the service, the configuration and the state?" n || die "cancelled"
                "$VENV/bin/rc-shepherd" service uninstall --purge --yes
            else
                "$VENV/bin/rc-shepherd" service uninstall
            fi
        elif [ -f "$UNIT_FILE" ]; then
            warn "$UNIT_FILE belongs to another installation: remove it with \`rc-shepherd service uninstall\`"
        elif [ "$PURGE" = 1 ]; then
            ask "Remove the configuration?" n || die "cancelled"
            rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/rc-shepherd"
        fi
        link="$BIN_DIR/rc-shepherd"
        if [ -L "$link" ] && [ "$(readlink "$link")" = "$VENV/bin/rc-shepherd" ]; then
            rm -f "$link"
            say "removed $link"
        fi
        if [ -f "$COMPLETION_FILE" ]; then
            rm -f "$COMPLETION_FILE"
            say "removed $COMPLETION_FILE"
        fi
        if [ -d "$APP_DIR" ]; then
            rm -rf "$APP_DIR"
            say "removed $APP_DIR"
        fi
        say "rc-shepherd uninstalled"
        exit 0
    fi

    # -- checks -------------------------------------------------------------------
    python_ok() {
        "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null
    }

    PYTHON="${RC_SHEPHERD_PYTHON:-}"
    if [ -n "$PYTHON" ]; then
        python_ok "$PYTHON" || die "$PYTHON is not Python 3.11 or newer"
    else
        for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
            if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
                PYTHON="$candidate"
                break
            fi
        done
        [ -n "$PYTHON" ] || die "Python 3.11 or newer is required (set RC_SHEPHERD_PYTHON to use another one)"
    fi

    if [ -z "$SOURCE" ]; then
        # Run from a checkout: install that checkout. Piped from curl: install from git.
        here=$(dirname -- "$0")
        if [ -f "$0" ] && [ -f "$here/pyproject.toml" ] && grep -q '^name = "rc-shepherd"' "$here/pyproject.toml"; then
            SOURCE=$(cd -- "$here" && pwd)
        else
            SOURCE="git+$REPO_URL@$REF"
        fi
    fi
    case "$SOURCE" in
        git+*) command -v git >/dev/null 2>&1 || die "git is required to install from $SOURCE" ;;
    esac
    command -v systemctl >/dev/null 2>&1 || warn "systemctl not found: the service cannot be installed"
    command -v claude >/dev/null 2>&1 || warn "claude not found in PATH: install Claude Code and log in first"

    # -- install ------------------------------------------------------------------
    say "installing rc-shepherd from $SOURCE"
    mkdir -p "$APP_DIR"
    if [ ! -x "$VENV/bin/python" ] || ! python_ok "$VENV/bin/python"; then
        rm -rf "$VENV"
        if ! "$PYTHON" -m venv "$VENV" 2>/dev/null; then
            rm -rf "$VENV"
            command -v uv >/dev/null 2>&1 || die "cannot create a virtual environment: install python3-venv (or uv)"
            uv venv --quiet --python "$PYTHON" "$VENV"
        fi
    fi
    # Reinstall every time: the same version number can come from another commit or tag.
    if [ -x "$VENV/bin/pip" ]; then
        PIP_DISABLE_PIP_VERSION_CHECK=1 "$VENV/bin/pip" install --quiet --upgrade --force-reinstall "$SOURCE"
    else
        uv pip install --quiet --python "$VENV/bin/python" --reinstall "$SOURCE"
    fi
    version=$("$VENV/bin/rc-shepherd" --version)

    mkdir -p "$BIN_DIR"
    ln -sf "$VENV/bin/rc-shepherd" "$BIN_DIR/rc-shepherd"
    mkdir -p "$(dirname -- "$COMPLETION_FILE")"
    "$VENV/bin/rc-shepherd" completion bash >"$COMPLETION_FILE"
    say "installed $version: $BIN_DIR/rc-shepherd (bash completion: $COMPLETION_FILE)"
    in_path=no
    case ":$PATH:" in
        *":$BIN_DIR:"*) in_path=yes ;;
    esac
    [ "$in_path" = yes ] || warn "$BIN_DIR is not in PATH: add it to your shell profile"

    # -- service ------------------------------------------------------------------
    if [ "$SERVICE" = 1 ] && command -v systemctl >/dev/null 2>&1; then
        if [ -f "$UNIT_FILE" ]; then
            if ! grep -q "$VENV/bin/python" "$UNIT_FILE"; then
                warn "the service runs another installation; switch it with: $BIN_DIR/rc-shepherd service install"
            elif ask "Restart the service on the new version? Work in progress in its sessions is interrupted." n; then
                if inside_unit; then
                    say "restarting the service: this session is served by it and will disconnect, then reattach"
                    systemctl --user --no-block restart "$UNIT_NAME"
                else
                    systemctl --user restart "$UNIT_NAME"
                    say "service restarted"
                fi
            else
                say "service not restarted: run \`systemctl --user restart $UNIT_NAME\` when convenient"
            fi
        elif ask "Install and start the rc-shepherd user service now?" y; then
            "$VENV/bin/rc-shepherd" service install
        else
            say "service not installed: run \`rc-shepherd service install\` when ready"
        fi
    fi

    say ""
    "$VENV/bin/rc-shepherd" doctor || true
}

main "$@"
