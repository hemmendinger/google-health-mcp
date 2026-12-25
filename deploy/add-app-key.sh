#!/bin/sh
# Lets the AI apps on one more computer start the server over SSH. Run as the server's own account:
#
#   sh google-health-mcp/deploy/add-app-key.sh KEY.pub       (without KEY.pub it reads standard input)
#
# The key can then do one thing only: start the server. In a line typed by hand, a small mistake can leave the
# key able to log in, which is why this script exists.

set -eu
umask 077

fail() {
    printf 'No key was added: %s\n' "$1" >&2
    exit 1
}

main() {
    [ "$(id -u)" -ne 0 ] || fail "run this as the account that runs the server, not as root."
    [ $# -le 1 ] || fail "give one file with one public key."

    launcher=$(cd "$(dirname "$0")/.." && pwd)/.venv/bin/google-health-mcp
    [ -x "$launcher" ] || fail "the server is not installed yet. Run deploy/install.sh first."
    case $launcher in
        *[!A-Za-z0-9/._-]*) fail "sshd would misread the path of the server: $launcher" ;;
    esac

    if [ $# -eq 1 ]; then
        [ -r "$1" ] || fail "there is no readable file $1."
        key=$(tr -d '\r' <"$1")
    else
        key=$(tr -d '\r')
    fi
    case $key in
        *"PRIVATE KEY"*) fail "this is the private key, which must stay on its computer. Use the .pub file." ;;
    esac
    [ "$(printf '%s\n' "$key" | wc -l)" -eq 1 ] || fail "there must be exactly one key, on one line."
    # The type must come first: anything in front of it would be options that weaken the restriction.
    case $key in
        "ssh-ed25519 "*) ;;
        *) fail "the line must start with ssh-ed25519." ;;
    esac
    fingerprint=$(printf '%s\n' "$key" | ssh-keygen -l -f - 2>/dev/null) || fail "this is not a valid key."

    folder=$HOME/.ssh
    list=$folder/authorized_keys
    mkdir -p "$folder"
    touch "$list"
    chmod 700 "$folder"
    chmod 600 "$list"
    if grep -q -F -e "$(printf '%s\n' "$key" | cut -d ' ' -f 2)" "$list"; then
        fail "this key is in $list already. AI apps need a key of their own, not the admin key."
    fi
    # A file that does not end with a new line would glue the new entry to the last one.
    [ -z "$(tail -c 1 "$list")" ] || echo >>"$list"
    printf 'restrict,command="%s serve" %s\n' "$launcher" "$key" >>"$list"
    printf 'Added a key that can only start the server: %s\n' "$fingerprint"
}

main "$@"; exit
