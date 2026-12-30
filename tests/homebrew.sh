#!/usr/bin/env bash
# Homebrew's first start and what puts it on PATH, run against an archive and
# folders made here. chown and getent are stand-ins: these tests aren't root.
# The image build unpacks the real archive and starts it (recipes/common.yml).
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
setup="$repo_root/files/system/usr/libexec/monolith/homebrew-setup"
test_root="$(mktemp -d)"
trap 'rm -rf -- "$test_root"' EXIT
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

bin="$test_root/bin" home="$test_root/linuxbrew" state="$test_root/state"
prefix="$home/.linuxbrew"
export CALLS="$test_root/calls" PASSWD="$test_root/passwd"
export MONOLITH_HOMEBREW_HOME="$home" MONOLITH_STATE="$state"
export MONOLITH_HOMEBREW_ARCHIVE="$test_root/homebrew.tar.zst"
mkdir -p "$bin" "$test_root/pack/home/linuxbrew/.linuxbrew/"{bin,Homebrew/bin}
brew="$test_root/pack/home/linuxbrew/.linuxbrew"
printf '#!/bin/sh\necho brew\n' >"$brew/Homebrew/bin/brew"
chmod +x "$brew/Homebrew/bin/brew"
ln -s ../Homebrew/bin/brew "$brew/bin/brew"
tar --zstd -cf "$MONOLITH_HOMEBREW_ARCHIVE" -C "$test_root/pack" home/linuxbrew/.linuxbrew
printf '#!/bin/sh\necho "chown $*" >>"$CALLS"\n' >"$bin/chown"
printf '#!/bin/sh\necho "restorecon $*" >>"$CALLS"\n' >"$bin/restorecon"
# getent passwd [UID]
cat >"$bin/getent" <<'EOF'
#!/bin/sh
[ -n "${2-}" ] || exec cat "$PASSWD"
awk -F: -v id="$2" '$3 == id { print; found = 1 } END { exit !found }' "$PASSWD"
EOF
chmod +x "$bin/"*
root='root:x:0:0::/root:/bin/bash'
nobody='nobody:x:65534:65534::/:/usr/sbin/nologin'
service='builder:x:1000:1000::/:/sbin/nologin'
run() { PATH="$bin:$PATH" "$setup"; }
fresh() { rm -rf "$home" "$state" "$CALLS"; : >"$CALLS"; printf '%s\n' "$@" >"$PASSWD"; }

# A new computer without an account: number 1000 gets it.
fresh "$root" "$nobody"
run >/dev/null
[ "$("$prefix/bin/brew")" = brew ] || fail "brew doesn't start"
grep -q '^chown -hR 1000:1000 ' "$CALLS" || fail "not given to 1000: $(cat "$CALLS")"
grep -q "^restorecon -RF $home$" "$CALLS" || fail "SELinux labels not set"
[ "$(stat -c %a "$prefix")" = 755 ] || fail "the folder's mode is $(stat -c %a "$prefix")"
[ -z "$(find "$home" -maxdepth 1 -name '.setup-*')" ] || fail "scratch folder left behind"

# The next start changes nothing while the owner exists.
printf '%s\n' "me:x:$(id -u):$(id -g)::/home/me:/bin/bash" >"$PASSWD"
: >"$CALLS"; run
[ ! -s "$CALLS" ] || fail "the second start did something: $(cat "$CALLS")"

# The owner doesn't exist, and there's an account now: it's handed over.
printf '%s\n' "$root" 'me:x:54321:54321::/home/me:/usr/bin/fish' >"$PASSWD"
run >/dev/null
grep -qx "chown -hR 54321:54321 $prefix" "$CALLS" || fail "not handed over: $(cat "$CALLS")"
# No account yet: it waits.
printf '%s\n' "$root" >"$PASSWD"; : >"$CALLS"; run
[ ! -s "$CALLS" ] || fail "handed over to nobody"

# Deleted by its owner: it stays away.
rm -rf "$prefix"; run
[ ! -e "$prefix" ] || fail "a deleted Homebrew came back"

# The first login account by number, not by its place in the list.
fresh "$root" "$service" 'two:x:1010:1010::/home/two:/bin/bash' 'one:x:1002:1005::/home/one:/bin/bash' "$nobody"
run >/dev/null
grep -q '^chown -hR 1002:1005 ' "$CALLS" || fail "wrong account: $(cat "$CALLS")"

# Somebody's own Homebrew isn't touched, now or later.
fresh "$root" "$nobody"
mkdir -p "$prefix"; echo mine >"$prefix/file"
run >/dev/null; run
[ "$(ls -A "$prefix")" = file ] && [ ! -s "$CALLS" ] || fail "an existing Homebrew was changed"

# A start that was cut short, and an archive that can't be read: no half Homebrew.
fresh "$root" "$nobody"
mkdir -p "$home/.setup-old"
run >/dev/null
[ ! -e "$home/.setup-old" ] || fail "an old scratch folder stayed"
fresh "$root" "$nobody"
if MONOLITH_HOMEBREW_ARCHIVE="$PASSWD" run >/dev/null 2>&1; then fail "a broken archive passed"; fi
[ ! -e "$prefix" ] && [ ! -e "$state/homebrew-set-up" ] || fail "a broken archive left something"
[ -z "$(ls -A "$home")" ] || fail "a broken archive left its scratch folder"

# The shells. The files name the real place, so the tests read copies that name
# this one.
fresh "$root" "$nobody"; run >/dev/null
mkdir -p "$prefix/etc/bash_completion.d" "$prefix/sbin"
echo 'completion_loaded=yes' >"$prefix/etc/bash_completion.d/tool"
for file in etc/profile.d/monolith-homebrew.sh usr/share/fish/vendor_conf.d/monolith-homebrew.fish; do
    sed "s|/home/linuxbrew/.linuxbrew|$prefix|g" "$repo_root/files/system/$file" >"$test_root/${file##*/}"
done
profile="$test_root/monolith-homebrew.sh"
clean=(env -i HOME="$test_root" PATH=/usr/bin:/bin)
want="/usr/bin:/bin:$prefix/bin:$prefix/sbin"
shells=(bash)
if command -v zsh >/dev/null; then shells+=(zsh); fi
for shell in "${shells[@]}"; do
    got="$("${clean[@]}" "$(command -v "$shell")" -c ". '$profile'; . '$profile'; echo \"\$PATH \$HOMEBREW_PREFIX\"")"
    [ "$got" = "$want $prefix" ] || fail "$shell: $got"
done
got="$("${clean[@]}" bash -c "set -eu; PS1=x; . '$profile'; echo \"\$completion_loaded\"")"
[ "$got" = yes ] || fail "no completions in bash"
# Someone who put Homebrew first keeps it first.
got="$("${clean[@]}" PATH="$prefix/bin:/usr/bin" bash -c ". '$profile'; echo \"\$PATH\"")"
[ "$got" = "$prefix/bin:/usr/bin" ] || fail "bash moved Homebrew: $got"
if fish="$(command -v fish)"; then
    got="$("${clean[@]}" "$fish" --no-config -c "source '$test_root/monolith-homebrew.fish'; source '$test_root/monolith-homebrew.fish'; string join : \$PATH; echo \$HOMEBREW_PREFIX" | paste -sd' ')"
    [ "$got" = "$want $prefix" ] || fail "fish: $got"
    got="$("${clean[@]}" PATH="$prefix/bin:$prefix/sbin:/usr/bin" "$fish" --no-config -c "source '$test_root/monolith-homebrew.fish'; string join : \$PATH")"
    [ "$got" = "$prefix/bin:$prefix/sbin:/usr/bin" ] || fail "fish moved Homebrew: $got"
fi
# Another account's Homebrew stays off PATH. / belongs to root, so a Homebrew
# there plays that part.
if [ "$(id -u)" != 0 ]; then
    sed -e "s|-O $prefix|-O /|" "$profile" >"$test_root/other.sh"
    sed -e "s|-O $prefix|-O /|" "$test_root/monolith-homebrew.fish" >"$test_root/other.fish"
    got="$("${clean[@]}" bash -c ". '$test_root/other.sh'; echo \"\$PATH\${HOMEBREW_PREFIX-}\"")"
    [ "$got" = /usr/bin:/bin ] || fail "bash: another account got Homebrew: $got"
    if [ -n "$fish" ]; then
        got="$("${clean[@]}" "$fish" --no-config -c "source '$test_root/other.fish'; string join : \$PATH")"
        [ "$got" = /usr/bin:/bin ] || fail "fish: another account got Homebrew: $got"
    fi
fi

echo 'Homebrew tests passed.'
