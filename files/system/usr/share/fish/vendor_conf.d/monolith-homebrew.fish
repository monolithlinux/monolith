# Homebrew for fish. Its programs come last on PATH and only its owner gets
# them; /etc/profile.d/monolith-homebrew.sh says why.
if test -x /home/linuxbrew/.linuxbrew/bin/brew; and test -O /home/linuxbrew/.linuxbrew
    set -q HOMEBREW_PREFIX; or set -gx HOMEBREW_PREFIX /home/linuxbrew/.linuxbrew
    set -q HOMEBREW_CELLAR; or set -gx HOMEBREW_CELLAR /home/linuxbrew/.linuxbrew/Cellar
    set -q HOMEBREW_REPOSITORY; or set -gx HOMEBREW_REPOSITORY /home/linuxbrew/.linuxbrew/Homebrew
    fish_add_path --global --path --append /home/linuxbrew/.linuxbrew/bin /home/linuxbrew/.linuxbrew/sbin
    # Tab completion for what it installs.
    if status is-interactive
        set -ga fish_complete_path /home/linuxbrew/.linuxbrew/share/fish/completions \
            /home/linuxbrew/.linuxbrew/share/fish/vendor_completions.d
    end
end
