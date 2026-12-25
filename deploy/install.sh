#!/bin/sh
# Installs the server on the Linux machine that runs it, or updates it. Run as the server's own account:
#
#   sh google-health-mcp/deploy/install.sh [REF]
#
# REF is a branch, tag or commit of the repository. The default is the newest commit of the main branch; an
# older commit takes the server back. The sign-in, the client file and the settings are not touched.
#
# A change to this script itself takes effect the next time it runs, because the copy that is running was read
# before the update.

set -eu
umask 077

fail() {
    printf 'Nothing was installed: %s\n' "$1" >&2
    exit 1
}

main() {
    [ "$(id -u)" -ne 0 ] || fail "run this as the account that runs the server, not as root."
    [ $# -le 1 ] || fail "give at most one branch, tag or commit."
    cd "$(dirname "$0")/.."

    command -v pgrep >/dev/null || fail "the program pgrep is missing (package procps)."
    if pgrep -u "$(id -u)" -f 'google-health-mcp serve' >/dev/null; then
        fail "the server is running. Quit the AI apps that use it, then run this again."
    fi

    check_out "${1:-}"
    install_uv "$(cat deploy/uv-version)"
    uv=$HOME/.local/bin/uv
    "$uv" python install
    # Without --reinstall-package a change of the code alone, without a new version number, is not installed.
    "$uv" sync --locked --no-dev --no-editable --managed-python --compile-bytecode \
        --reinstall-package google-health-mcp
    # The sign-in checks this folder again. It is made here because the OAuth client file has to be put into it.
    mkdir -p "$HOME/.google-health-mcp"

    version=$(.venv/bin/python -c '
from importlib.metadata import version
print(version("google-health-mcp"))')
    commit=$(git log -1 --format='%h of %cs: %s')
    printf 'Installed google-health-mcp %s from commit %s\n' "$version" "$commit"
}

# Switches the checkout to a branch, tag or commit of the remote repository.
check_out() {
    git fetch --quiet --prune --tags --force origin
    git remote set-head origin --auto >/dev/null
    case $1 in
        "") wanted=origin/HEAD ;;
        -*) fail "'$1' is not a branch, tag or commit." ;;
        *) wanted=$1 ;;
    esac
    # A branch means its newest state on the remote, not a copy in this checkout.
    commit=$(git rev-parse --quiet --verify "origin/$wanted^{commit}" ||
        git rev-parse --quiet --verify "$wanted^{commit}") ||
        fail "the repository has no branch, tag or commit called '$wanted'."
    git checkout --quiet --detach "$commit"
}

# Installs this version of uv from its maker, unless it is there already.
install_uv() {
    if [ "$("$HOME/.local/bin/uv" --version 2>/dev/null | cut -d ' ' -f 2)" = "$1" ]; then
        return
    fi
    installer=$(mktemp)
    trap 'rm -f "$installer"' EXIT
    curl --fail --silent --show-error --location --proto =https --output "$installer" \
        "https://astral.sh/uv/$1/install.sh"
    UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR=$HOME/.local/bin sh "$installer"
}

main "$@"; exit
