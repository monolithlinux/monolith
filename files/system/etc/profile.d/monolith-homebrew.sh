# shellcheck shell=sh
# Homebrew for bash and zsh; fish has its own file in vendor_conf.d.
#
# Its programs come last on PATH, so a package that Homebrew pulls in, such as
# its own dbus or python, never replaces the system's. Only the account that
# owns Homebrew gets it: it can't install anything for anyone else, and root
# must not run programs a user can change.
# shellcheck disable=SC3067 # sh is bash here, and -O works in zsh too
if [ -x /home/linuxbrew/.linuxbrew/bin/brew ] && [ -O /home/linuxbrew/.linuxbrew ]; then
    export HOMEBREW_PREFIX="${HOMEBREW_PREFIX:-/home/linuxbrew/.linuxbrew}"
    export HOMEBREW_CELLAR="${HOMEBREW_CELLAR:-/home/linuxbrew/.linuxbrew/Cellar}"
    export HOMEBREW_REPOSITORY="${HOMEBREW_REPOSITORY:-/home/linuxbrew/.linuxbrew/Homebrew}"
    case ":$PATH:" in
        *:/home/linuxbrew/.linuxbrew/bin:*) ;;
        *) export PATH="$PATH:/home/linuxbrew/.linuxbrew/bin:/home/linuxbrew/.linuxbrew/sbin" ;;
    esac
    # Tab completion for what it installs, in an interactive bash.
    if [ -n "${BASH_VERSION-}" ] && [ -n "${PS1-}" ]; then
        for _monolith_brew in /home/linuxbrew/.linuxbrew/etc/bash_completion.d/*; do
            # shellcheck disable=SC1090
            [ -r "$_monolith_brew" ] && . "$_monolith_brew"
        done
        unset _monolith_brew
    fi
fi
