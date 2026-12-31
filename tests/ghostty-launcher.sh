#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
test_root="$(mktemp -d)"
trap 'rm -rf -- "$test_root"' EXIT

# Substitute only the two installed paths, so the real launcher can run against
# fixtures without Ghostty, a display server, or changes to the test user's home.
sed \
    -e "s|/usr/share/monolith/ghostty/config|$test_root/defaults|g" \
    -e "s|/usr/bin/ghostty.real|$test_root/ghostty|g" \
    "$repo_root/files/kde/usr/bin/monolith-ghostty" > "$test_root/launcher"
chmod +x "$test_root/launcher"
printf 'command = /usr/bin/fish\nfont-size = 12\n' > "$test_root/defaults"
cat > "$test_root/ghostty" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\0' "$@" > "$GHOSTTY_TEST_ARGS"
umask > "$GHOSTTY_TEST_UMASK"
exit "${GHOSTTY_TEST_EXIT:-0}"
EOF
chmod +x "$test_root/ghostty"

export HOME="$test_root/home with spaces"
export XDG_CONFIG_HOME="$test_root/config with spaces"
export XDG_STATE_HOME="$test_root/state with spaces"
export GHOSTTY_TEST_ARGS="$test_root/args"
export GHOSTTY_TEST_UMASK="$test_root/umask"
mkdir -p "$HOME"
launcher="$test_root/launcher"
config_dir="$XDG_CONFIG_HOME/ghostty"

# First launch installs complete private defaults, keeps the caller's umask,
# and preserves argument boundaries and shell metacharacters verbatim.
umask 022
arguments=(--working-directory="/tmp/folder with spaces" -e fish -c 'printf "%s" "$HOME;$(false)"')
"$launcher" "${arguments[@]}"
printf '%s\0' "${arguments[@]}" > "$test_root/expected-args"
cmp "$test_root/expected-args" "$GHOSTTY_TEST_ARGS"
cmp "$test_root/defaults" "$config_dir/config.ghostty"
[[ "$(stat -c '%a' "$config_dir/config.ghostty")" == 600 ]]
[[ "$(stat -c '%a' "$config_dir")" == 700 ]]
[[ "$(cat "$GHOSTTY_TEST_UMASK")" == 0022 ]]

# A subsequent launch does not refresh or replace user settings, including an
# intentionally empty file. Both Ghostty config filenames are respected.
for name in config config.ghostty; do
    rm -rf -- "$config_dir"
    mkdir -p "$config_dir"
    printf 'font-size = 18\n' > "$config_dir/$name"
    cp "$config_dir/$name" "$test_root/expected-config"
    "$launcher"
    cmp "$test_root/expected-config" "$config_dir/$name"
    [[ "$(find "$config_dir" -mindepth 1 -maxdepth 1 | wc -l)" -eq 1 ]]
    : > "$config_dir/$name"
    "$launcher"
    [[ ! -s "$config_dir/$name" ]]
done

# Dangling symlinks and directories are also existing user configurations;
# leave any resulting diagnostic to Ghostty, without writing through them.
for name in config config.ghostty; do
    rm -rf -- "$config_dir"
    mkdir -p "$config_dir"
    ln -s "$test_root/missing-target" "$config_dir/$name"
    "$launcher"
    [[ -L "$config_dir/$name" && ! -e "$test_root/missing-target" ]]
    [[ "$(find "$config_dir" -mindepth 1 -maxdepth 1 | wc -l)" -eq 1 ]]
    rm -- "$config_dir/$name"
    mkdir "$config_dir/$name"
    "$launcher"
    [[ -d "$config_dir/$name" ]]
    [[ -z "$(find "$config_dir/$name" -mindepth 1 -print -quit)" ]]
done

# Without XDG_CONFIG_HOME, use HOME/.config. Concurrent first launches must
# publish one complete file, clean up temporary files, and all reach Ghostty.
unset XDG_CONFIG_HOME XDG_STATE_HOME
config_dir="$HOME/.config/ghostty"
pids=()
for index in {1..12}; do
    GHOSTTY_TEST_ARGS="$test_root/args-$index" "$launcher" "$index" &
    pids+=("$!")
done
for pid in "${pids[@]}"; do
    wait "$pid"
done
cmp "$test_root/defaults" "$config_dir/config.ghostty"
[[ "$(find "$config_dir" -mindepth 1 -maxdepth 1 | wc -l)" -eq 1 ]]
for index in {1..12}; do
    printf '%s\0' "$index" > "$test_root/expected-args"
    cmp "$test_root/expected-args" "$test_root/args-$index"
done

# A failing config directory must report an error instead of launching with
# missing defaults; Ghostty's exit status must also survive the exec.
export XDG_CONFIG_HOME="$test_root/blocked-config"
touch "$XDG_CONFIG_HOME"
if "$launcher" 2> "$test_root/error"; then
    printf 'Expected invalid config directory to fail\n' >&2
    exit 1
fi
[[ -s "$test_root/error" ]]
unset XDG_CONFIG_HOME
status=0
GHOSTTY_TEST_EXIT=42 "$launcher" || status="$?"
[[ "$status" == 42 ]]

# ---- Settings from before Monolith had its own colors ----
# Earlier launchers wrote these two files. The launcher only knows their
# checksums, so they are written out here exactly as they were.
printf '%s\n' \
    "# Keep Monolith's terminal shell and font when moving from Ptyxis." \
    '# Copied on first launch only; subsequent changes belong to the user.' \
    'command = /usr/bin/fish' \
    'font-family = JetBrainsMono Nerd Font' \
    'font-size = 12' > "$test_root/old-1"
printf '%s\n' "$(cat "$test_root/old-1")" '' \
    '# Show GTK titlebar buttons on KDE and use Gruvbox Dark Medium.' \
    'window-decoration = client' \
    'gtk-titlebar = true' \
    'theme = base16-gruvbox-dark-medium' > "$test_root/old-2"
old="$test_root/old-2"

export XDG_CONFIG_HOME="$test_root/config with spaces"
export XDG_STATE_HOME="$test_root/state with spaces"
config_dir="$XDG_CONFIG_HOME/ghostty"
settings="$config_dir/config.ghostty"
printf '%s\0' "${arguments[@]}" > "$test_root/expected-args"

# An account with a copy of this file as its settings, before its first start
# after the update.
account() {
    rm -rf -- "$XDG_CONFIG_HOME" "$XDG_STATE_HOME"
    mkdir -p -- "$config_dir"
    cp -- "$1" "$settings"
}
# Ghostty starts with its arguments, and the settings are now this file.
starts_with() {
    rm -f -- "$GHOSTTY_TEST_ARGS"
    "$launcher" "${arguments[@]}"
    cmp "$test_root/expected-args" "$GHOSTTY_TEST_ARGS"
    cmp "$1" "$settings"
}

# Settings nobody changed become the new defaults, private and with nothing left
# beside them. That happens once: an old file that is put back stays.
for file in "$test_root/old-1" "$test_root/old-2"; do
    account "$file"
    starts_with "$test_root/defaults"
    [[ "$(stat -c '%a' "$settings")" == 600 ]]
    [[ "$(find "$config_dir" -mindepth 1 | wc -l)" -eq 1 ]]
    cp -- "$file" "$settings"
    starts_with "$file"
done

# So does the old file on an account that started with the new defaults.
rm -rf -- "$XDG_CONFIG_HOME" "$XDG_STATE_HOME"
starts_with "$test_root/defaults"
cp -- "$old" "$settings"
starts_with "$old"

# Any change keeps the file, down to an empty line at the end, and undoing the
# change later doesn't switch it either.
for change in 's/^font-size = 12$/font-size = 14/' '$s/$/\n/'; do
    account "$old"
    sed -i "$change" "$settings"
    ! cmp -s "$old" "$settings" || exit 1
    cp -- "$settings" "$test_root/expected-config"
    starts_with "$test_root/expected-config"
    cp -- "$old" "$settings"
    starts_with "$old"
done

# Going back to Gruvbox takes one line, as the docs say, and it holds even if the
# launcher's note that it already looked is gone.
account "$repo_root/files/kde/usr/share/monolith/ghostty/config"
sed -i 's/^theme = .*/theme = base16-gruvbox-dark-medium/' "$settings"
cp -- "$settings" "$test_root/expected-config"
starts_with "$test_root/expected-config"

# A second settings file, or a link into somebody's dotfiles, is their own setup.
account "$old"
printf 'font-size = 18\n' > "$config_dir/config"
starts_with "$old"
account "$old"
ln -s "$test_root/missing-target" "$config_dir/config"
starts_with "$old"
account "$old"
mv -- "$settings" "$test_root/dotfiles-config"
ln -s "$test_root/dotfiles-config" "$settings"
starts_with "$old"
[[ -L "$settings" ]]

# Without a place for the note, the switch still works.
account "$old"
: > "$XDG_STATE_HOME"
starts_with "$test_root/defaults"

# Root may write anywhere, so these two need an ordinary user.
if ((EUID != 0)); then
    # A write-protected file stays, and nothing asks about it.
    account "$old"
    chmod 400 "$settings"
    starts_with "$old"
    # A folder that can't be written doesn't keep Ghostty from opening. The next
    # start tries again.
    account "$old"
    chmod 500 "$config_dir"
    starts_with "$old"
    chmod 700 "$config_dir"
    starts_with "$test_root/defaults"
fi

# Several windows opening at once all start, and the settings are complete.
account "$old"
pids=()
for index in {1..12}; do
    GHOSTTY_TEST_ARGS="$test_root/args-$index" "$launcher" "$index" &
    pids+=("$!")
done
for pid in "${pids[@]}"; do
    wait "$pid"
done
cmp "$test_root/defaults" "$settings"
[[ "$(find "$config_dir" -mindepth 1 | wc -l)" -eq 1 ]]
for index in {1..12}; do
    printf '%s\0' "$index" > "$test_root/expected-args"
    cmp "$test_root/expected-args" "$test_root/args-$index"
done

printf 'Ghostty launcher tests passed\n'
