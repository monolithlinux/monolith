#!/usr/bin/env bash
# Offline end-to-end checks for software ownership, updates, and cleanup.
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
manager="$repo_root/files/system/usr/libexec/monolith/software"
# A checkout-local TMPDIR also covers non-/tmp paths on normal checkouts.
test_root="$(mktemp -d "$repo_root/.monolith-software-test.XXXXXX")"
trap 'rm -rf -- "$test_root"' EXIT
mock_bin="$test_root/mock-bin"
fixtures="$test_root/fixtures"
mkdir -p "$mock_bin" "$fixtures"

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
assert_absent() { [ ! -e "$1" ] && [ ! -L "$1" ] || fail "unexpected path: $1"; }
assert_file_equals() { cmp -s -- "$1" "$2" || fail "files differ: $1 and $2"; }

# Every Crafting App, as the catalog lists them.
read -r -a crafting_apps <<<"$(sed -n 's/^CRAFTING_TOOLS=(\(.*\))$/\1/p' "$manager")"
[ "${#crafting_apps[@]}" -gt 0 ] || fail 'could not read CRAFTING_TOOLS from the catalog'

# Release fixtures. v9.9.9 publishes programs that fail to start.
for version in v1.0.0 v2.0.0 v9.9.9; do
    dir="$fixtures/$version"
    mkdir -p "$dir/superfile-src/dist/superfile-linux-$version-amd64"
    for tool in omp herdr claude opencode codex tea spf; do
        if [ "$version" = v9.9.9 ]; then
            printf '#!/bin/sh\necho "broken %s" >&2\nexit 3\n' "$tool" >"$dir/$tool"
        else
            printf '#!/bin/sh\nprintf "%%s\\n" "%s %s"\n' "$tool" "$version" >"$dir/$tool"
        fi
        chmod 0755 "$dir/$tool"
    done
    plain="${version#v}"
    cp -- "$dir/omp" "$dir/omp-linux-x64"
    (cd "$dir" && sha256sum omp-linux-x64 >SHA256SUMS.txt)
    cp -- "$dir/tea" "$dir/tea-$plain-linux-amd64"
    (cd "$dir" && sha256sum "tea-$plain-linux-amd64" >"tea-$plain-linux-amd64.sha256")
    cp -- "$dir/spf" "$dir/superfile-src/dist/superfile-linux-$version-amd64/spf"
    tar -czf "$dir/superfile-linux-$version-amd64.tar.gz" -C "$dir/superfile-src" dist
    (cd "$dir" && {
        printf '%064d  superfile-linux-%s-arm64.tar.gz\n' 0 "$version"
        sha256sum "superfile-linux-$version-amd64.tar.gz"
    } >"superfile-$version-checksums.txt")
    # A Flatpak bundle that the fake flatpak installs; see tests/gear-lever-apps.py.
    printf '{"app": "org.moonfin.linux", "version": "%s", "runtime": "org.gnome.Platform/x86_64/50"}\n' \
        "$plain" >"$dir/Moonfin_Linux_v$plain.flatpak"
    # The Crafting Apps tag vX.Y.Z but name their bundles X.Y.Z, the version
    # Flatpak reports.
    for app in "${crafting_apps[@]}"; do
        printf '{"app": "ai.storyteller.%s", "version": "%s", "runtime": "org.freedesktop.Platform/x86_64/26.08"}\n' \
            "$app" "$plain" >"$dir/$app-$plain-linux-x86_64.flatpak"
    done
    # Plezy tags X.Y.Z, and its bundle's name carries no version.
    printf '{"app": "com.edde746.plezy", "version": "%s", "runtime": "org.gnome.Platform/x86_64/50"}\n' \
        "$plain" >"$dir/plezy-linux-x64.flatpak"
done
# A correctly checksummed Superfile archive without the expected program.
mkdir -p "$fixtures/bad-archive/dist/elsewhere"
cp -- "$fixtures/v2.0.0/spf" "$fixtures/bad-archive/dist/elsewhere/spf"
tar -czf "$fixtures/bad-archive/superfile-linux-v2.0.0-amd64.tar.gz" -C "$fixtures/bad-archive" dist
(cd "$fixtures/bad-archive" && sha256sum superfile-linux-v2.0.0-amd64.tar.gz >superfile-v2.0.0-checksums.txt)

cat >"$mock_bin/curl" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >>"$MOCK_CURL_ARGS_LOG"
output= url=
while [ "$#" -gt 0 ]; do
    case "$1" in
        -o|--output) output="$2"; shift 2 ;;
        --retry|--retry-delay|--connect-timeout|--max-time|--speed-limit|--speed-time) shift 2 ;;
        http://*|https://*) url="$1"; shift ;;
        -*) shift ;;
        *) echo "Unexpected curl argument: $1" >&2; exit 90 ;;
    esac
done
printf '%s\n' "$url" >>"$MOCK_CURL_LOG"
if [ -n "${MOCK_CURL_FAIL_MATCH:-}" ] && [[ "$url" == *"$MOCK_CURL_FAIL_MATCH"* ]]; then
    echo "Injected download failure" >&2
    exit 22
fi
version="$MOCK_VERSION"
plain="${version#v}"
dir="$MOCK_FIXTURES/$version"

# GitHub release metadata with an uploaded asset and its digest. TAG defaults
# to the release version.
github_release() {
    local repo="$1" name="$2" file="$3" tag="${4:-$version}" digest
    case "${MOCK_DIGEST:-normal}" in
        normal) digest="\"sha256:$(sha256sum -- "$file" | cut -d ' ' -f 1)\"" ;;
        missing) digest=null ;;
        wrong) digest="\"sha256:$(printf '%064d' 0)\"" ;;
    esac
    printf '{"tag_name":"%s","draft":false,"assets":[' "$tag"
    printf '{"name":"%s.sig","browser_download_url":"https://github.com/%s/releases/download/%s/%s.sig","state":"uploaded","digest":null},' \
        "$name" "$repo" "$tag" "$name"
    printf '{"name":"%s","browser_download_url":"https://github.com/%s/releases/download/%s/%s","state":"uploaded","digest":%s}]}\n' \
        "$name" "$repo" "$tag" "$name" "$digest"
}

payload=
case "$url" in
    https://api.github.com/repos/can1357/oh-my-pi/releases/latest|https://api.github.com/repos/yorukot/superfile/releases/latest|https://gitea.com/api/v1/repos/gitea/tea/releases/latest)
        printf '{"name":"release","tag_name":"%s","body":"\\"tag_name\\": \\"v0.0.0-decoy\\""}\n' "$version"
        exit 0 ;;
    # Moonfin tags its releases without a leading v.
    https://api.github.com/repos/Moonfin-Client/Moonfin-Core/releases/latest)
        github_release Moonfin-Client/Moonfin-Core "Moonfin_Linux_v$plain.flatpak" \
            "$dir/Moonfin_Linux_v$plain.flatpak" "$plain"
        exit 0 ;;
    https://api.github.com/repos/storytold/*/releases/latest)
        app="${url#https://api.github.com/repos/storytold/}"
        app="${app%%/*}"
        github_release "storytold/$app" "$app-$plain-linux-x86_64.flatpak" \
            "$dir/$app-$plain-linux-x86_64.flatpak"
        exit 0 ;;
    https://api.github.com/repos/edde746/plezy/releases/latest)
        github_release edde746/plezy plezy-linux-x64.flatpak "$dir/plezy-linux-x64.flatpak" "$plain"
        exit 0 ;;
    # The sources the upstream installers read their newest version from.
    https://downloads.claude.ai/claude-code-releases/stable)
        printf '%s\n' "$plain"
        exit 0 ;;
    https://releases.openai.com/codex/channels/latest)
        printf '{"tag_name":"rust-%s","assets":[]}\n' "$version"
        exit 0 ;;
    https://api.github.com/repos/anomalyco/opencode/releases/latest)
        printf '{"tag_name":"%s"}\n' "$version"
        exit 0 ;;
    https://herdr.dev/latest.json)
        printf '{\n  "version": "%s",\n  "assets": {}\n}\n' "$plain"
        exit 0 ;;
    https://github.com/can1357/oh-my-pi/releases/download/"$version"/omp-linux-x64)
        payload="$dir/omp-linux-x64" ;;
    https://github.com/can1357/oh-my-pi/releases/download/"$version"/SHA256SUMS.txt)
        payload="$dir/SHA256SUMS.txt" ;;
    https://github.com/Moonfin-Client/Moonfin-Core/releases/download/"$plain"/Moonfin_Linux_v"$plain".flatpak)
        payload="$dir/Moonfin_Linux_v$plain.flatpak" ;;
    https://github.com/storytold/*/releases/download/"$version"/*-"$plain"-linux-x86_64.flatpak)
        payload="$dir/${url##*/}" ;;
    https://github.com/edde746/plezy/releases/download/"$plain"/plezy-linux-x64.flatpak)
        payload="$dir/plezy-linux-x64.flatpak" ;;
    https://dl.gitea.com/tea/"$plain"/tea-"$plain"-linux-amd64)
        payload="$dir/tea-$plain-linux-amd64" ;;
    https://dl.gitea.com/tea/"$plain"/tea-"$plain"-linux-amd64.sha256)
        payload="$dir/tea-$plain-linux-amd64.sha256" ;;
    https://github.com/yorukot/superfile/releases/download/"$version"/superfile-linux-"$version"-amd64.tar.gz)
        payload="$dir/superfile-linux-$version-amd64.tar.gz"
        [ "${MOCK_BAD_ARCHIVE:-0}" != 1 ] || payload="$MOCK_FIXTURES/bad-archive/superfile-linux-$version-amd64.tar.gz" ;;
    https://github.com/yorukot/superfile/releases/download/"$version"/superfile-"$version"-checksums.txt)
        payload="$dir/superfile-$version-checksums.txt"
        [ "${MOCK_BAD_ARCHIVE:-0}" != 1 ] || payload="$MOCK_FIXTURES/bad-archive/superfile-$version-checksums.txt" ;;
    https://herdr.dev/install.sh) payload="$MOCK_FIXTURES/install-herdr.sh" ;;
    https://claude.ai/install.sh) payload="$MOCK_FIXTURES/install-claude.sh" ;;
    https://opencode.ai/install) payload="$MOCK_FIXTURES/install-opencode.sh" ;;
    https://chatgpt.com/codex/install.sh) payload="$MOCK_FIXTURES/install-codex.sh" ;;
    *) echo "Unmocked URL (network prohibited): $url" >&2; exit 91 ;;
esac
if [ "${MOCK_SUMS:-normal}" = missing-entry ] && [[ "$url" == *.sha256 || "$url" == *checksums.txt ]]; then
    printf '%064d  some-other-file\n' 0 >"${output:-/dev/stdout}"
    exit 0
fi
if [ -n "$output" ]; then
    cp -- "$payload" "$output"
    if [ -n "${MOCK_CORRUPT_MATCH:-}" ] && [[ "$url" == *"$MOCK_CORRUPT_MATCH"* ]]; then
        printf '# corrupted download fixture\n' >>"$output"
    fi
else
    cat -- "$payload"
fi
MOCK

cat >"$mock_bin/mv" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
args=("$@")
if [ "${#args[@]}" -ge 2 ]; then
    source_path="${args[${#args[@]}-2]}"
    destination_path="${args[${#args[@]}-1]}"
    if [ -n "${MOCK_FAIL_PUBLISH_TOOL:-}" ] &&
        [[ "$source_path" == "$MOCK_MANAGED_ROOT"/.stage.* ]] &&
        [ "$destination_path" = "$MOCK_MANAGED_ROOT/$MOCK_FAIL_PUBLISH_TOOL" ] &&
        [ ! -e "$MOCK_MV_FAILURE_SEEN" ]; then
        : >"$MOCK_MV_FAILURE_SEEN"
        echo "Injected publication move failure" >&2
        exit 73
    fi
    if [ -n "${MOCK_FAIL_MOVE_DESTINATION:-}" ] &&
        [ "$destination_path" = "$MOCK_FAIL_MOVE_DESTINATION" ] &&
        [ ! -e "$MOCK_MV_FAILURE_SEEN" ]; then
        : >"$MOCK_MV_FAILURE_SEEN"
        echo "Injected launcher/marker move failure" >&2
        exit 73
    fi
fi
exec /usr/bin/mv "$@"
MOCK

cat >"$mock_bin/uname" <<'MOCK'
#!/bin/sh
if [ "${1:-}" = -m ]; then echo x86_64; else exec /usr/bin/uname "$@"; fi
MOCK

# Installers optionally pause after changing files so tests can interrupt
# them or overlap another action at a known point.
cat >"$fixtures/block.sh" <<'MOCK'
mock_block() {
    if [ -n "${MOCK_BLOCK_FILE:-}" ]; then
        : >"$MOCK_BLOCK_FILE.started"
        tries=0
        while [ ! -e "$MOCK_BLOCK_FILE" ] && [ "$tries" -lt 600 ]; do
            sleep 0.05
            tries=$((tries + 1))
        done
    fi
}
MOCK
cat >"$fixtures/install-herdr.sh" <<'MOCK'
#!/bin/sh
set -eu
. "$MOCK_FIXTURES/block.sh"
mkdir -p "$HERDR_INSTALL_DIR"
cp "$MOCK_FIXTURES/$MOCK_VERSION/herdr" "$HERDR_INSTALL_DIR/herdr"
mock_block
if [ "${MOCK_INSTALLER_FAIL:-}" = herdr ]; then echo "Injected installer failure" >&2; exit 1; fi
MOCK
cat >"$fixtures/install-claude.sh" <<'MOCK'
#!/bin/sh
set -eu
. "$MOCK_FIXTURES/block.sh"
[ "${1:-}" = stable ] || { echo "expected the stable channel" >&2; exit 2; }
# Like the native build, program files follow XDG_DATA_HOME.
data="${XDG_DATA_HOME:-$HOME/.local/share}"
mkdir -p "$data/claude/versions" "$HOME/.local/bin"
cp "$MOCK_FIXTURES/$MOCK_VERSION/claude" "$data/claude/versions/$MOCK_VERSION"
ln -sfn "$data/claude/versions/$MOCK_VERSION" "$HOME/.local/bin/claude"
printf '{"installMethod":"native","version":"%s"}\n' "$MOCK_VERSION" >"$HOME/.claude.json"
mock_block
if [ "${MOCK_INSTALLER_FAIL:-}" = claude ]; then echo "Injected installer failure" >&2; exit 1; fi
MOCK
cat >"$fixtures/install-opencode.sh" <<'MOCK'
#!/bin/sh
set -eu
# Like the upstream installer, an inherited VERSION pins the release.
version="${VERSION:-$MOCK_VERSION}"
[ -x "$MOCK_FIXTURES/$version/opencode" ] || { echo "no OpenCode release $version" >&2; exit 1; }
mkdir -p "$HOME/.opencode/bin"
cp "$MOCK_FIXTURES/$version/opencode" "$HOME/.opencode/bin/opencode"
if [ "${MOCK_INSTALLER_FAIL:-}" = opencode ]; then echo "Injected installer failure" >&2; exit 1; fi
MOCK
cat >"$fixtures/install-codex.sh" <<'MOCK'
#!/bin/sh
set -eu
# Like the upstream installer, CODEX_HOME relocates and CODEX_RELEASE pins.
codex_home="${CODEX_HOME:-$HOME/.codex}"
version="${CODEX_RELEASE:-$MOCK_VERSION}"
[ -x "$MOCK_FIXTURES/$version/codex" ] || { echo "no Codex release $version" >&2; exit 1; }
[ "${CODEX_NON_INTERACTIVE:-}" = true ] || { echo "installer would prompt" >&2; exit 1; }
root="$codex_home/packages/standalone"
mkdir -p "$root/releases/$version" "${CODEX_INSTALL_DIR:?}"
cp "$MOCK_FIXTURES/$version/codex" "$root/releases/$version/codex"
ln -sfn "$root/releases/$version/codex" "$CODEX_INSTALL_DIR/codex"
if [ "${MOCK_INSTALLER_FAIL:-}" = codex ]; then echo "Injected installer failure" >&2; exit 1; fi
MOCK
# Sunshine's setup runs these. Each logs its arguments; sudo then runs the
# command as the test user, unless MOCK_SUDO_FAIL makes it fail like a
# cancelled password prompt. systemctl reports units as disabled.
cat >"$mock_bin/sudo" <<'MOCK'
#!/usr/bin/env bash
printf 'sudo %s\n' "$*" >>"$MOCK_HOST_LOG"
if [ -n "${MOCK_SUDO_FAIL:-}" ]; then echo "sudo: a password is required" >&2; exit 1; fi
exec "$@"
MOCK
cat >"$mock_bin/systemctl" <<'MOCK'
#!/usr/bin/env bash
printf 'systemctl %s\n' "$*" >>"$MOCK_HOST_LOG"
case " $* " in *" is-enabled "*) exit 1 ;; esac
MOCK
cat >"$mock_bin/modprobe" <<'MOCK'
#!/usr/bin/env bash
printf 'modprobe %s\n' "$*" >>"$MOCK_HOST_LOG"
MOCK
# The KDE editions come with Ghostty; its themes are only offered beside it.
printf '#!/bin/sh\nexit 0\n' >"$mock_bin/ghostty"
chmod 0755 "$mock_bin"/*
# Flatpak answers from a per-case model state; see tests/gear-lever-apps.py.
fake_flatpak="$repo_root/tests/gear-lever-apps.py"
python3 "$fake_flatpak" install-fake-flatpak "$mock_bin" "$fixtures/flatpak-state.json"
# The catalog's own functions, loaded without running it, describe each app.
catalog_lib="$test_root/catalog/software"
mkdir -p "$test_root/catalog"
cp -- "$repo_root/files/system/usr/libexec/monolith/common.sh" "$test_root/catalog/"
[ "$(tail -n 1 "$manager")" = 'main "$@"' ] || fail 'the catalog no longer ends with main "$@"'
sed '$d' "$manager" >"$catalog_lib"
# One line per app: ID, how it installs, name, category, Flatpak ID, what
# removal keeps, description, and the category arrays that list it.
catalog_table="$test_root/catalog.tsv"
HOME="$test_root/catalog-home" PATH="$mock_bin:$PATH" bash -c '
. "$1"
declare -A label=([CLI_TOOLS]="Developer CLIs" [AI_TOOLS]="AI coding" [GAMING_TOOLS]=Gaming [MEDIA_TOOLS]=Media
    [CRAFTING_TOOLS]="Crafting Apps" [COMMUNICATION_TOOLS]=Communication [APPEARANCE_TOOLS]=Appearance)
for tool in "${ALL_TOOLS[@]}"; do
    if [ "$tool" = ghostty-themes ]; then kind=ghostty
    elif is_gear_lever_app "$tool"; then kind=gear-lever
    elif flatpak_bundle_release "$tool" >/dev/null; then kind=bundle
    elif is_flatpak_app "$tool"; then kind=flathub
    elif declare -F "install_$tool" >/dev/null &&
        declare -f "install_$tool" | grep -Eq "with_native_rollback|download_installer"; then kind=installer
    elif declare -F "install_$tool" >/dev/null; then kind=release
    else kind=none
    fi
    id=-
    if is_flatpak_app "$tool"; then id="$(flatpak_app_id "$tool")"; fi
    arrays=""
    for array in "${!label[@]}"; do
        declare -n members="$array"
        for member in "${members[@]}"; do
            [ "$member" != "$tool" ] || arrays="${arrays:+$arrays,}${label[$array]}"
        done
        unset -n members
    done
    printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$tool" "$kind" "$(tool_name "$tool")" \
        "$(tool_category "$tool" || echo -)" "$id" "$(kept_data "$tool")" \
        "$(tool_description "$tool" || echo -)" "${arrays:--}"
done' catalog "$catalog_lib" >"$catalog_table" || fail 'could not describe the catalog'

# catalog_field TOOL COLUMN: one column of the catalog table.
catalog_field() {
    awk -F '\t' -v tool="$1" -v column="$2" '$1 == tool { print $column }' "$catalog_table"
}

prism_id=org.prismlauncher.PrismLauncher
prism_ref="https://dl.flathub.org/repo/appstream/$prism_id.flatpakref"
moonfin_id=org.moonfin.linux

# The release download that Monolith records for Moonfin VERSION.
moonfin_url() {
    printf 'https://github.com/Moonfin-Client/Moonfin-Core/releases/download/%s/Moonfin_Linux_v%s.flatpak\n' "$1" "$1"
}

setup_case() {
    case_root="$test_root/$1"
    case_home="$case_root/home"
    managed_root="$case_root/data/monolith/software"
    state_root="$case_root/state/monolith/software"
    bin_dir="$case_home/.local/bin"
    release_version=v1.0.0
    fail_publish_tool=
    fail_move_destination=
    fail_download_match=
    corrupt_match=
    digest_mode=normal
    sums_mode=normal
    bad_archive=0
    installer_fail=
    block_file=
    extra_env=()
    mkdir -p "$case_home" "$case_root"/{data,state,config,cache,runtime,tmp} "$bin_dir"
    : >"$case_root/curl.log"
    : >"$case_root/host.log"
    sudo_fail=
    cp -- "$fixtures/flatpak-state.json" "$case_root/flatpak-state.json"
}

monolith_env() {
    monolith_command=(env -i HOME="$case_home" USER=monolith-test LOGNAME=monolith-test
        SHELL=/bin/bash LC_ALL=C PATH="$mock_bin:/usr/bin:/bin"
        XDG_DATA_HOME="$case_root/data" XDG_STATE_HOME="$case_root/state"
        XDG_CONFIG_HOME="$case_root/config" XDG_CACHE_HOME="$case_root/cache"
        XDG_RUNTIME_DIR="$case_root/runtime" TMPDIR="$case_root/tmp"
        MOCK_FIXTURES="$fixtures" MOCK_VERSION="$release_version"
        MOCK_CURL_LOG="$case_root/curl.log" MOCK_CURL_FAIL_MATCH="$fail_download_match"
        MOCK_CURL_ARGS_LOG="$case_root/curl-args.log"
        MOCK_CORRUPT_MATCH="$corrupt_match" MOCK_DIGEST="$digest_mode" MOCK_SUMS="$sums_mode"
        MOCK_BAD_ARCHIVE="$bad_archive" MOCK_INSTALLER_FAIL="$installer_fail"
        MOCK_BLOCK_FILE="$block_file"
        MOCK_FAIL_PUBLISH_TOOL="$fail_publish_tool" MOCK_MANAGED_ROOT="$managed_root"
        MOCK_FAIL_MOVE_DESTINATION="$fail_move_destination"
        MOCK_MV_FAILURE_SEEN="$case_root/mv-failed"
        MONOLITH_TEST_FLATPAK_STATE="$case_root/flatpak-state.json"
        MONOLITH_MODULES_LOAD_DIR="$case_root/etc/modules-load.d"
        MOCK_HOST_LOG="$case_root/host.log" MOCK_SUDO_FAIL="$sudo_fail"
        "${extra_env[@]}" "$manager")
}

run_monolith() {
    monolith_env
    "${monolith_command[@]}" "$@"
}

expect_failure() {
    if run_monolith "$@" >"$case_root/expected-failure.log" 2>&1; then
        fail "command unexpectedly succeeded: $*"
    fi
}

assert_failure_reported() {
    local name="$1"
    grep -Eq "^  $name +Failed" "$case_root/expected-failure.log" || fail "$name failure was not reported"
    if grep -Fxq "Installed $name." "$case_root/expected-failure.log"; then
        fail "$name was reported as installed after a failure"
    fi
}

assert_version() {
    local command="$1" expected="$2" actual
    actual="$("$bin_dir/$command" --version)"
    [ "$actual" = "$expected" ] || fail "expected $expected; got $actual"
}

assert_launcher_under() {
    local command="$1" root="$2"
    [ -L "$bin_dir/$command" ] || fail "$command launcher is not a symlink"
    case "$(readlink -f -- "$bin_dir/$command")" in
        "$root"/*) ;;
        *) fail "$command launcher points outside $root" ;;
    esac
}

assert_no_temp_leaks() {
    local leftovers
    leftovers="$(find "$case_root/tmp" -mindepth 1 -print)"
    [ -z "$leftovers" ] || fail "TMPDIR leaked: $leftovers"
    if [ -d "$managed_root" ]; then
        leftovers="$(find "$managed_root" -mindepth 1 -maxdepth 1 \( -name '.stage.*' -o -name '.rollback.*' \) -print)"
        [ -z "$leftovers" ] || fail "staging/rollback directories leaked: $leftovers"
    fi
    leftovers="$(find "$bin_dir" -maxdepth 1 -name '*.monolith.*' -print)"
    [ -z "$leftovers" ] || fail "temporary launchers leaked: $leftovers"
    if [ -d "$state_root" ]; then
        leftovers="$(find "$state_root" -maxdepth 1 -name '*.managed.tmp.*' -print)"
        [ -z "$leftovers" ] || fail "temporary markers leaked: $leftovers"
    fi
}

# Seed settings, logins, and sessions that installs and removals must keep.
seed_user_data() {
    local path
    for path in "$@"; do
        mkdir -p "$(dirname -- "$path")"
        printf 'user data for %s\n' "$path" >"$path"
        printf '%s\n' "$path" >>"$case_root/seeded-files"
    done
    while IFS= read -r path; do sha256sum -- "$path"; done <"$case_root/seeded-files" >"$case_root/seeded.sha256"
}

assert_user_data_preserved() {
    sha256sum --check --quiet "$case_root/seeded.sha256" || fail 'user data changed'
}

# Replace top-level keys of the case's Flatpak model, such as "apps" or "faults".
flatpak_state() {
    python3 "$fake_flatpak" update-fake-flatpak "$case_root/flatpak-state.json" "$1"
}

# Print each flatpak call the manager made as one line of arguments.
flatpak_calls() {
    [ -f "$case_root/flatpak-state.json.calls" ] || return 0
    python3 -c '
import json, sys
for line in open(sys.argv[1]):
    record = json.loads(line)
    if "argv" in record:
        print(" ".join(record["argv"]))' "$case_root/flatpak-state.json.calls"
}

forget_flatpak_calls() {
    rm -f -- "$case_root/flatpak-state.json.calls"
}

assert_flatpak_called() {
    flatpak_calls >"$case_root/flatpak-calls.log"
    grep -Fxq -- "$1" "$case_root/flatpak-calls.log" || fail "flatpak was not called with: $1"
}

assert_no_flatpak_changes() {
    flatpak_calls >"$case_root/flatpak-calls.log"
    if grep -Eq '^(install|update|uninstall) ' "$case_root/flatpak-calls.log"; then
        fail "unexpected flatpak changes: $(grep -E '^(install|update|uninstall) ' "$case_root/flatpak-calls.log")"
    fi
}

assert_flatpak_modelled() {
    if grep -q '"unmodelled"' "$case_root/flatpak-state.json.calls" 2>/dev/null; then
        fail "unmodelled flatpak calls: $(grep '"unmodelled"' "$case_root/flatpak-state.json.calls")"
    fi
}

# Print one top-level key of the case's Flatpak model as JSON.
flatpak_model() {
    python3 -c '
import json, sys
print(json.dumps(json.load(open(sys.argv[1])).get(sys.argv[2]), sort_keys=True))' \
        "$case_root/flatpak-state.json" "$1"
}

# Print an app's installations in the model, such as {"user": "11.1.1"}.
app_installations() {
    python3 -c '
import json, sys
state = json.load(open(sys.argv[1]))
print(json.dumps(state.get("apps", {}).get(sys.argv[2], {}), sort_keys=True))' \
        "$case_root/flatpak-state.json" "$1"
}

prism_installations() {
    app_installations "$prism_id"
}

assert_moonfin_installations() {
    [ "$(app_installations "$moonfin_id")" = "$1" ] ||
        fail "unexpected Moonfin installations: $(app_installations "$moonfin_id")"
}

write_prism_marker() {
    mkdir -p "$state_root"
    printf 'version=%s\nsource=%s\n' "$1" "$prism_ref" >"$state_root/prismlauncher.managed"
}

assert_listed() {
    local category="$1" name="$2" expected="$3"
    run_monolith list >"$case_root/list.log"
    grep -Eq "^$category +$name +$expected\$" "$case_root/list.log" ||
        fail "$name is not listed as '$expected': $(grep -F "$name" "$case_root/list.log")"
}

assert_prism_listed() {
    assert_listed Gaming 'Prism Launcher' "$1"
}

assert_moonfin_listed() {
    assert_listed Media Moonfin "$1"
}

seed_omp_data() {
    mkdir -p "$case_home/.omp/agent/sessions"
    printf 'user configuration\n' >"$case_home/.omp/agent/config.yml"
    printf 'authentication and session database fixture\n' >"$case_home/.omp/agent/agent.db"
    printf 'session fixture\n' >"$case_home/.omp/agent/sessions/session.jsonl"
    cp -a -- "$case_home/.omp" "$case_root/omp-data-before"
}

assert_omp_data_preserved() {
    diff -r -- "$case_root/omp-data-before" "$case_home/.omp" || fail 'OMP user data changed'
}

# Install v1, update to v2, and remove one static tool while user data stays.
static_lifecycle() {
    local tool="$1"
    shift
    local commands=("$@") command
    run_monolith install "$tool"
    for command in "${commands[@]}"; do
        assert_launcher_under "$command" "$managed_root/$tool"
        assert_version "$command" "$command v1.0.0"
    done
    assert_user_data_preserved
    release_version=v2.0.0
    run_monolith update "$tool"
    for command in "${commands[@]}"; do
        assert_launcher_under "$command" "$managed_root/$tool"
        assert_version "$command" "$command v2.0.0"
    done
    assert_user_data_preserved
    run_monolith remove "$tool"
    for command in "${commands[@]}"; do
        assert_absent "$bin_dir/$command"
    done
    assert_absent "$managed_root/$tool"
    assert_absent "$state_root/$tool.managed"
    assert_user_data_preserved
    assert_no_temp_leaks
}

# Install TOOL at the current release and record what a failed update keeps.
snapshot_install() {
    local tool="$1" command
    shift
    run_monolith install "$tool"
    cp -- "$state_root/$tool.managed" "$case_root/$tool.marker-before"
    for command in "$@"; do
        readlink -- "$bin_dir/$command" >"$case_root/$command.link-before"
        cp -- "$(readlink -f -- "$bin_dir/$command")" "$case_root/$command.bytes-before"
        "$bin_dir/$command" --version >"$case_root/$command.version-before"
    done
}

# A failed update must keep the previous program, launchers, and marker.
assert_failed_update_preserves() {
    local tool="$1" name="$2" command
    shift 2
    expect_failure update "$tool"
    assert_failure_reported "$name"
    for command in "$@"; do
        [ "$(readlink -- "$bin_dir/$command")" = "$(cat -- "$case_root/$command.link-before")" ] ||
            fail "$command launcher changed"
        assert_file_equals "$case_root/$command.bytes-before" "$(readlink -f -- "$bin_dir/$command")"
        assert_version "$command" "$(cat -- "$case_root/$command.version-before")"
    done
    assert_file_equals "$case_root/$tool.marker-before" "$state_root/$tool.managed"
    assert_no_temp_leaks
}

display_name() {
    case "$1" in
        claude) echo 'Claude Code' ;;
        codex) echo 'Codex CLI' ;;
        opencode) echo OpenCode ;;
        omp) echo 'Oh My Pi' ;;
        tea) echo Tea ;;
        superfile) echo Superfile ;;
        *) echo "$1" ;;
    esac
}

test_omp_lifecycle() {
    seed_omp_data
    run_monolith install omp
    [ -L "$bin_dir/omp" ] || fail 'OMP launcher is not a symlink'
    [ "$(readlink -f -- "$bin_dir/omp")" = "$managed_root/omp/bin/omp" ] || fail 'wrong OMP launcher target'
    assert_version omp 'omp v1.0.0'
    assert_omp_data_preserved
    release_version=v2.0.0
    run_monolith update omp
    assert_version omp 'omp v2.0.0'
    grep -qx 'version=v2.0.0' "$state_root/omp.managed" || fail 'OMP marker did not update'
    assert_omp_data_preserved
    run_monolith remove omp
    assert_absent "$bin_dir/omp"
    assert_absent "$managed_root/omp"
    assert_absent "$state_root/omp.managed"
    assert_omp_data_preserved
    assert_no_temp_leaks
}

test_omp_unmanaged_launcher() {
    cp -- "$fixtures/v1.0.0/omp" "$case_root/unmanaged-omp"
    ln -s "$case_root/unmanaged-omp" "$bin_dir/omp"
    expect_failure install omp
    [ "$(readlink -- "$bin_dir/omp")" = "$case_root/unmanaged-omp" ] || fail 'external launcher replaced'
    assert_file_equals "$fixtures/v1.0.0/omp" "$case_root/unmanaged-omp"
    assert_absent "$state_root/omp.managed"
    [ ! -s "$case_root/curl.log" ] || fail 'conflicting install downloaded files'
}

test_omp_replaced_launcher() {
    seed_omp_data
    run_monolith install omp
    rm -- "$bin_dir/omp"
    printf 'user replacement\n' >"$bin_dir/omp"
    cp -- "$bin_dir/omp" "$case_root/replacement-before"
    : >"$case_root/curl.log"
    release_version=v2.0.0
    expect_failure update omp
    assert_file_equals "$case_root/replacement-before" "$bin_dir/omp"
    [ ! -s "$case_root/curl.log" ] || fail 'replaced launcher update downloaded files'
    run_monolith remove omp
    assert_file_equals "$case_root/replacement-before" "$bin_dir/omp"
    assert_absent "$managed_root/omp"
    assert_omp_data_preserved
}

test_omp_checksum_failure() {
    seed_omp_data
    snapshot_install omp omp
    release_version=v2.0.0
    corrupt_match=omp-linux-x64
    assert_failed_update_preserves omp 'Oh My Pi' omp
    assert_omp_data_preserved
}

test_failed_publication() {
    run_monolith install tea
    cp -- "$state_root/tea.managed" "$case_root/marker-before"
    release_version=v2.0.0
    fail_publish_tool=tea
    expect_failure update tea
    [ -f "$case_root/mv-failed" ] || fail 'publication fault was not reached'
    assert_version tea 'tea v1.0.0'
    assert_file_equals "$case_root/marker-before" "$state_root/tea.managed"
    assert_no_temp_leaks
    fail_publish_tool=
    run_monolith update tea
    assert_version tea 'tea v2.0.0'
}

assert_failed_commit_preserves_install() {
    local destination="$1" original_launcher
    run_monolith install tea
    cp -- "$state_root/tea.managed" "$case_root/marker-before"
    original_launcher="$(readlink -- "$bin_dir/tea")"
    release_version=v2.0.0
    fail_move_destination="$destination"
    expect_failure update tea
    [ -f "$case_root/mv-failed" ] || fail 'late publication fault was not reached'
    assert_version tea 'tea v1.0.0'
    [ "$(readlink -- "$bin_dir/tea")" = "$original_launcher" ] || fail 'original launcher not restored'
    assert_file_equals "$case_root/marker-before" "$state_root/tea.managed"
    assert_no_temp_leaks
    fail_move_destination=
    run_monolith update tea
    assert_version tea 'tea v2.0.0'
    assert_no_temp_leaks
}

test_failed_launcher_publication() {
    assert_failed_commit_preserves_install "$bin_dir/tea"
}

test_failed_marker_publication() {
    assert_failed_commit_preserves_install "$state_root/tea.managed"
}

test_download_failure_cleanup() {
    fail_download_match=tea-1.0.0-linux-amd64
    expect_failure install tea
    assert_failure_reported Tea
    assert_absent "$bin_dir/tea"
    assert_absent "$state_root/tea.managed"
    assert_no_temp_leaks
    fail_download_match=
    run_monolith install tea
    assert_version tea 'tea v1.0.0'
    assert_no_temp_leaks
}

test_batch_preflight() {
    expect_failure install tea not-a-tool
    assert_absent "$bin_dir/tea"
    [ ! -s "$case_root/curl.log" ] || fail 'invalid install batch performed downloads'
    expect_failure install not-a-tool tea
    [ ! -s "$case_root/curl.log" ] || fail 'invalid install batch performed downloads'
    run_monolith install tea
    cp -- "$state_root/tea.managed" "$case_root/marker-before"
    release_version=v2.0.0
    : >"$case_root/curl.log"
    expect_failure update tea not-a-tool
    expect_failure update tea superfile
    assert_version tea 'tea v1.0.0'
    assert_file_equals "$case_root/marker-before" "$state_root/tea.managed"
    [ ! -s "$case_root/curl.log" ] || fail 'invalid update batch performed downloads'
    expect_failure remove tea not-a-tool
    expect_failure remove tea superfile
    assert_version tea 'tea v1.0.0'
    assert_file_equals "$case_root/marker-before" "$state_root/tea.managed"
}

test_empty_update_all() {
    run_monolith update >"$case_root/update.log"
    grep -Fxq 'No Monolith-managed software is installed.' "$case_root/update.log" ||
        fail 'empty update did not report that nothing is managed'
    [ ! -s "$case_root/curl.log" ] || fail 'empty update performed downloads'
}

# A marker can outlive its catalog entry: Monolith stopped offering nak, and an
# account that installed it before still has its marker. The catalog leaves an
# app it no longer offers alone: the marker stays, update and list carry on
# with the rest, and its ID is refused before anything is downloaded. An app
# that is out for a while, as the Epic Games Launcher was while Epic published
# no AppImage, joins no_longer_offered until it is back.
test_apps_no_longer_offered_are_left_alone() {
    local gone action no_longer_offered=(nak)
    mkdir -p "$state_root"
    for gone in "${no_longer_offered[@]}"; do
        printf 'written by an older Monolith\n' >"$state_root/$gone.managed"
    done

    run_monolith update >"$case_root/update.log"
    grep -Fxq 'No Monolith-managed software is installed.' "$case_root/update.log" ||
        fail 'update did not ignore the apps the catalog no longer offers'
    for gone in "${no_longer_offered[@]}"; do
        for action in install remove update; do
            expect_failure "$action" "$gone"
            grep -Fxq "Error: unknown tool: $gone" "$case_root/expected-failure.log" ||
                fail "$action $gone was not refused as an unknown tool"
        done
    done
    [ ! -s "$case_root/curl.log" ] || fail 'an app the catalog no longer offers caused downloads'

    run_monolith install tea
    release_version=v2.0.0
    run_monolith update >"$case_root/update.log"
    grep -Eq '^  Tea +Updated$' "$case_root/update.log" || fail 'update skipped Tea beside the leftover markers'
    [ "$(grep -Ec '^  [^ ].* +(Updated|Up to date|Failed \(exit [0-9]+\))$' "$case_root/update.log")" -eq 1 ] ||
        fail 'update reported on more than Tea'
    run_monolith list >"$case_root/list.log"
    grep -Eq '^Developer CLIs +Tea +installed ' "$case_root/list.log" ||
        fail 'list did not show Tea beside the leftover markers'
    # Monolith News reads the same states, separated by tabs.
    run_monolith __status >"$case_root/status.log"
    grep -Fxq $'tea\tTea\tinstalled' "$case_root/status.log" || fail 'Monolith News would not see that Tea is installed'
    grep -Fxq $'superfile\tSuperfile\tnot installed' "$case_root/status.log" ||
        fail 'Monolith News would not offer to install Superfile'
    [ "$(cut -f 1,2 "$case_root/status.log")" = "$(run_monolith __ids)" ] || fail 'the states are not one per app'
    [ "$(tail -n +3 "$case_root/list.log" | wc -l)" -eq "$(run_monolith __ids | wc -l)" ] ||
        fail 'list showed something other than the catalog entries'
    for gone in "${no_longer_offered[@]}"; do
        [ "$(cat -- "$state_root/$gone.managed")" = 'written by an older Monolith' ] ||
            fail "the marker of $gone was changed or removed"
    done
}

# Ghostty's themes are only offered where Ghostty is installed, as in the KDE
# editions, or where Monolith installed them before.
test_ghostty_themes_need_ghostty() {
    local action
    run_monolith list >"$case_root/list.log"
    grep -Eq '^Appearance +Ghostty Themes +not installed' "$case_root/list.log" ||
        fail 'Ghostty Themes is not listed beside Ghostty'
    run_monolith help | grep -Fxq '  Appearance       ghostty-themes' ||
        fail 'help does not name ghostty-themes beside Ghostty'

    extra_env=(MONOLITH_GHOSTTY=no-ghostty-here)
    run_monolith list >"$case_root/list.log"
    if grep -Eqi 'ghostty|appearance' "$case_root/list.log"; then fail 'Ghostty Themes is listed without Ghostty'; fi
    grep -Eq '^Developer CLIs +Tea +not installed' "$case_root/list.log" || fail 'the rest of the list is gone'
    [ "$(tail -n +3 "$case_root/list.log" | wc -l)" -eq "$(run_monolith __ids | wc -l)" ] ||
        fail 'list and tab completion disagree without Ghostty'
    if run_monolith __ids | grep -qi ghostty; then fail 'tab completion offers ghostty-themes without Ghostty'; fi
    # The daily download check still gets every app.
    run_monolith __catalog | grep -Fxq $'ghostty-themes\tGhostty Themes' ||
        fail 'the whole catalog lacks ghostty-themes without Ghostty'
    [ "$(run_monolith __catalog | wc -l)" -eq $(($(run_monolith __ids | wc -l) + 1)) ] ||
        fail 'the whole catalog is not one app longer than what is offered without Ghostty'
    if run_monolith help | grep -Eqi 'ghostty|appearance'; then fail 'help names Appearance without Ghostty'; fi
    run_monolith help | grep -Fxq '  Communication    fluxer fluxer-canary' || fail 'help lost its other tools'
    for action in install remove update; do
        expect_failure "$action" ghostty-themes
        grep -Fxq "Error: Ghostty Themes needs Ghostty, which isn't installed here" \
            "$case_root/expected-failure.log" || fail "$action ghostty-themes did not say why it can't"
    done
    expect_failure install no-such-tool
    grep -Fxq 'Error: unknown tool: no-such-tool' "$case_root/expected-failure.log" ||
        fail 'an unknown tool was not refused as one'
    [ ! -s "$case_root/curl.log" ] || fail 'something was downloaded for Ghostty Themes without Ghostty'
    run_monolith update >"$case_root/update.log" || fail 'update with nothing installed failed without Ghostty'

    # Themes Monolith installed before stay listed, so they can be removed.
    mkdir -p "$state_root"
    printf 'version=1\nsource=test\n' >"$state_root/ghostty-themes.managed"
    run_monolith list >"$case_root/list.log"
    grep -Eq '^Appearance +Ghostty Themes +' "$case_root/list.log" ||
        fail 'themes Monolith installed are hidden without Ghostty'
    run_monolith help | grep -Fxq '  Appearance       ghostty-themes' ||
        fail 'help hides ghostty-themes that Monolith installed'
}

# An update leaves healthy items that already have the newest release alone:
# it reads only release metadata and republishes nothing. Install still
# reinstalls on request, and a failed version lookup never counts as current.
test_update_skips_current_items() {
    local tools=(tea superfile omp herdr claude codex opencode) tool name
    local names=(Tea Superfile 'Oh My Pi' Herdr 'Claude Code' 'Codex CLI' OpenCode)
    run_monolith install "${tools[@]}"
    for tool in "${tools[@]}"; do
        cp -- "$state_root/$tool.managed" "$case_root/$tool.marker-before"
    done
    : >"$case_root/curl.log"
    run_monolith update >"$case_root/update.log"
    for name in "${names[@]}"; do
        grep -Eq "^  $name +Up to date\$" "$case_root/update.log" || fail "$name was not reported up to date"
    done
    if grep -Ev '/releases/latest$|/claude-code-releases/stable$|/channels/latest$|/latest\.json$' \
        "$case_root/curl.log"; then
        fail 'an update with nothing newer downloaded files'
    fi
    for tool in "${tools[@]}"; do
        assert_file_equals "$case_root/$tool.marker-before" "$state_root/$tool.managed"
    done
    assert_no_temp_leaks

    : >"$case_root/curl.log"
    run_monolith install tea
    grep -q '/tea-1\.0\.0-linux-amd64$' "$case_root/curl.log" || fail 'install did not download Tea again'

    release_version=v2.0.0
    run_monolith update >"$case_root/update.log"
    for name in "${names[@]}"; do
        grep -Eq "^  $name +Updated\$" "$case_root/update.log" || fail "$name was not updated"
    done
    assert_version tea 'tea v2.0.0'
    assert_version claude 'claude v2.0.0'
    assert_version herdr 'herdr v2.0.0'

    fail_download_match=downloads.claude.ai
    run_monolith update claude >"$case_root/update.log" 2>&1
    grep -Fq 'could not check for a newer Claude Code; running its installer' "$case_root/update.log" ||
        fail 'the failed version lookup was not reported'
    grep -Eq '^  Claude Code +Updated$' "$case_root/update.log" || fail 'Claude Code installer did not run'
    assert_no_temp_leaks
}

test_batch_continues_after_failure() {
    fail_download_match=omp-linux-x64
    expect_failure install tea omp herdr
    assert_failure_reported 'Oh My Pi'
    grep -Eq '^  Tea +Installed' "$case_root/expected-failure.log" || fail 'Tea result missing'
    grep -Eq '^  Herdr +Installed' "$case_root/expected-failure.log" || fail 'Herdr result missing'
    assert_version tea 'tea v1.0.0'
    assert_version herdr 'herdr v1.0.0'
    assert_absent "$bin_dir/omp"
    assert_absent "$state_root/omp.managed"
    # Update-all also continues past a failing item.
    release_version=v2.0.0
    fail_download_match=tea-2.0.0
    expect_failure update
    assert_failure_reported Tea
    assert_version tea 'tea v1.0.0'
    assert_version herdr 'herdr v2.0.0'
    assert_no_temp_leaks
}

test_tea_lifecycle() {
    seed_user_data "$case_root/config/tea/config.yml"
    static_lifecycle tea tea
}

test_superfile_lifecycle() {
    seed_user_data "$case_root/config/superfile/config.toml" "$case_root/data/superfile/state.json"
    static_lifecycle superfile spf
}

test_herdr_lifecycle() {
    mkdir -p "$case_root/config/herdr"
    printf 'session configuration\n' >"$case_root/config/herdr/config.toml"
    cp -- "$case_root/config/herdr/config.toml" "$case_root/herdr-config-before"
    run_monolith install herdr
    [ -L "$bin_dir/herdr" ] || fail 'Herdr launcher is not managed symlink'
    [ "$(readlink -f -- "$bin_dir/herdr")" = "$managed_root/herdr/bin/herdr" ] || fail 'wrong Herdr launcher target'
    release_version=v2.0.0
    run_monolith update herdr
    assert_version herdr 'herdr v2.0.0'
    run_monolith remove herdr
    assert_absent "$bin_dir/herdr"
    assert_absent "$managed_root/herdr"
    assert_file_equals "$case_root/herdr-config-before" "$case_root/config/herdr/config.toml"
    assert_no_temp_leaks
}

test_checksum_list_failures() {
    snapshot_install tea tea
    snapshot_install superfile spf
    release_version=v2.0.0
    corrupt_match=tea-2.0.0-linux-amd64
    assert_failed_update_preserves tea Tea tea
    corrupt_match=superfile-linux-v2.0.0-amd64.tar.gz
    assert_failed_update_preserves superfile Superfile spf
    corrupt_match=
    sums_mode=missing-entry
    assert_failed_update_preserves tea Tea tea
    assert_failed_update_preserves superfile Superfile spf
}

test_bad_archive_and_broken_program() {
    snapshot_install superfile spf
    snapshot_install tea tea
    release_version=v2.0.0
    bad_archive=1
    assert_failed_update_preserves superfile Superfile spf
    bad_archive=0
    release_version=v9.9.9
    assert_failed_update_preserves tea Tea tea
}

test_regular_file_adoption() {
    local tool
    cp -- "$fixtures/v1.0.0/omp" "$bin_dir/omp"
    cp -- "$fixtures/v1.0.0/tea" "$bin_dir/tea"
    release_version=v2.0.0
    run_monolith install omp tea
    for tool in omp tea; do
        [ -f "$state_root/$tool.managed" ] || fail "$tool was not adopted"
    done
    assert_launcher_under omp "$managed_root/omp"
    assert_launcher_under tea "$managed_root/tea"
    assert_version omp 'omp v2.0.0'
    assert_version tea 'tea v2.0.0'
    assert_no_temp_leaks
}

# Adoption replaces the launcher before writing the marker, so a failure there
# must put the adopted program back as it was.
test_failed_adoption_restores_originals() {
    cp -- "$fixtures/v1.0.0/tea" "$bin_dir/tea"
    cp -- "$bin_dir/tea" "$case_root/tea-before"
    fail_move_destination="$state_root/tea.managed"
    expect_failure install tea
    [ -f "$case_root/mv-failed" ] || fail 'adoption fault was not reached'
    [ -f "$bin_dir/tea" ] && [ ! -L "$bin_dir/tea" ] || fail 'tea was not restored as a file'
    [ -x "$bin_dir/tea" ] || fail 'tea lost its mode'
    assert_file_equals "$case_root/tea-before" "$bin_dir/tea"
    assert_absent "$state_root/tea.managed"
    assert_absent "$managed_root/tea"
    [ ! -s "$case_root/curl.log" ] || fail 'failed adoption continued to a download'
    assert_no_temp_leaks
    fail_move_destination=
    run_monolith install tea
    assert_launcher_under tea "$managed_root/tea"
    assert_version tea 'tea v1.0.0'
}

test_claude_broken_launcher_needs_repair() {
    mkdir -p "$case_root/data/claude/versions" "$state_root"
    ln -s "$case_root/data/claude/versions/missing" "$bin_dir/claude"
    printf 'version=1.0.0 (Claude Code)\nsource=https://claude.ai/install.sh\n' >"$state_root/claude.managed"
    run_monolith list >"$case_root/list.log"
    grep -Eq '^AI coding +Claude Code +needs repair' "$case_root/list.log" || fail 'broken Claude launcher looked installed'
    # Repair reinstalls through the native installer and keeps settings.
    seed_user_data "$case_home/.claude/settings.json"
    run_monolith update claude
    assert_version claude 'claude v1.0.0'
    run_monolith list >"$case_root/list.log"
    grep -Eq '^AI coding +Claude Code +installed +1\.0\.0' "$case_root/list.log" || fail 'repaired Claude not listed'
    assert_user_data_preserved
}

test_native_installers() {
    mkdir -p "$case_home/.claude" "$case_root/config/opencode"
    printf 'Claude auth/config\n' >"$case_home/.claude/settings.json"
    printf 'OpenCode config\n' >"$case_root/config/opencode/opencode.json"
    cp -- "$case_home/.claude/settings.json" "$case_root/claude-before"
    cp -- "$case_root/config/opencode/opencode.json" "$case_root/opencode-before"
    run_monolith install claude opencode
    assert_version claude 'claude v1.0.0'
    assert_version opencode 'opencode v1.0.0'
    [ -L "$bin_dir/opencode" ] || fail 'OpenCode launcher missing'
    assert_absent "$bin_dir/install"
    release_version=v2.0.0
    run_monolith update claude opencode
    assert_version claude 'claude v2.0.0'
    assert_version opencode 'opencode v2.0.0'
    assert_absent "$bin_dir/update"
    run_monolith remove claude opencode
    assert_absent "$bin_dir/claude"
    assert_absent "$bin_dir/opencode"
    assert_absent "$case_root/data/claude"
    assert_absent "$case_home/.opencode/bin"
    assert_file_equals "$case_root/claude-before" "$case_home/.claude/settings.json"
    assert_file_equals "$case_root/opencode-before" "$case_root/config/opencode/opencode.json"
    assert_no_temp_leaks
}

test_codex_lifecycle_and_inherited_environment() {
    seed_user_data "$case_home/.codex/auth.json" "$case_home/.codex/config.toml" \
        "$case_home/.codex/sessions/2026/10/01/session.jsonl" "$case_root/config/opencode/opencode.json"
    mkdir -p "$case_root/foreign-codex"
    printf 'foreign profile\n' >"$case_root/foreign-codex/config.toml"
    cp -a -- "$case_root/foreign-codex" "$case_root/foreign-codex-before"
    # Inherited variables must neither relocate nor pin the managed installs.
    extra_env=(CODEX_HOME="$case_root/foreign-codex" CODEX_RELEASE=v1.0.0 VERSION=v1.0.0)
    run_monolith install codex opencode
    assert_launcher_under codex "$case_home/.codex/packages/standalone"
    assert_version codex 'codex v1.0.0'
    assert_version opencode 'opencode v1.0.0'
    release_version=v2.0.0
    run_monolith update codex opencode
    assert_launcher_under codex "$case_home/.codex/packages/standalone"
    assert_version codex 'codex v2.0.0'
    assert_version opencode 'opencode v2.0.0'
    diff -r -- "$case_root/foreign-codex-before" "$case_root/foreign-codex" || fail 'foreign CODEX_HOME changed'
    assert_user_data_preserved
    run_monolith remove codex opencode
    assert_absent "$bin_dir/codex"
    assert_absent "$bin_dir/opencode"
    assert_absent "$case_home/.codex/packages"
    assert_absent "$case_home/.opencode"
    assert_user_data_preserved
    assert_no_temp_leaks
}

test_native_failures_roll_back() {
    local tool
    seed_user_data "$case_home/.claude/settings.json" "$case_home/.codex/auth.json" \
        "$case_root/config/opencode/opencode.json"
    for tool in claude codex opencode; do
        snapshot_install "$tool" "$tool"
    done
    release_version=v2.0.0
    for tool in claude codex opencode; do
        installer_fail="$tool"
        assert_failed_update_preserves "$tool" "$(display_name "$tool")" "$tool"
    done
    installer_fail=
    assert_absent "$case_root/data/claude/versions/v2.0.0"
    # A new program that cannot report its version is rolled back too.
    release_version=v9.9.9
    assert_failed_update_preserves claude 'Claude Code' claude
    assert_failed_update_preserves codex 'Codex CLI' codex
    # So is a failure to publish the marker.
    release_version=v2.0.0
    fail_move_destination="$state_root/claude.managed"
    assert_failed_update_preserves claude 'Claude Code' claude
    [ -f "$case_root/mv-failed" ] || fail 'marker fault was not reached'
    assert_user_data_preserved
    fail_move_destination=
    run_monolith update claude
    assert_version claude 'claude v2.0.0'
}

test_native_adoption() {
    mkdir -p "$case_home/.opencode/bin"
    cp -- "$fixtures/v1.0.0/opencode" "$case_home/.opencode/bin/opencode"
    release_version=v2.0.0
    run_monolith install opencode
    [ -L "$bin_dir/opencode" ] || fail 'adopted OpenCode has no launcher'
    assert_version opencode 'opencode v2.0.0'
    # A launcher the user replaced is never taken over.
    rm -- "$bin_dir/opencode"
    printf '#!/bin/sh\necho mine\n' >"$bin_dir/opencode"
    chmod 0755 "$bin_dir/opencode"
    cp -- "$bin_dir/opencode" "$case_root/opencode-replacement"
    expect_failure update opencode
    grep -Fq "$bin_dir/opencode no longer points to the Monolith-managed copy" "$case_root/expected-failure.log" ||
        fail 'replaced OpenCode launcher was not named'
    assert_file_equals "$case_root/opencode-replacement" "$bin_dir/opencode"
}

test_herdr_legacy_launcher() {
    cp -- "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    mkdir -p "$state_root"
    printf 'version=legacy\nsource=https://herdr.dev/install.sh\n' >"$state_root/herdr.managed"
    expect_failure update herdr
    assert_file_equals "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    [ ! -s "$case_root/curl.log" ] || fail 'legacy launcher was updated before ownership resolved'
    run_monolith remove herdr
    assert_file_equals "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    assert_absent "$state_root/herdr.managed"
}

test_herdr_replaced_launcher() {
    run_monolith install herdr
    rm -- "$bin_dir/herdr"
    cp -- "$fixtures/v2.0.0/herdr" "$case_root/external-herdr"
    ln -s "$case_root/external-herdr" "$bin_dir/herdr"
    expect_failure update herdr
    run_monolith remove herdr
    [ "$(readlink -- "$bin_dir/herdr")" = "$case_root/external-herdr" ] || fail 'replaced Herdr symlink removed'
    assert_file_equals "$fixtures/v2.0.0/herdr" "$case_root/external-herdr"
    assert_absent "$managed_root/herdr"
}

# Older Monolith versions put Herdr directly in ~/.local/bin, where Herdr's
# own updater replaces it in place. On request, adopt that copy, then update.
test_legacy_herdr_adoption() {
    cp -- "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    mkdir -p "$state_root"
    printf 'version=herdr 0.9.0\nsource=https://herdr.dev/install.sh\n' >"$state_root/herdr.managed"
    seed_user_data "$case_root/config/herdr/config.toml"
    release_version=v2.0.0
    run_monolith __action adopt herdr
    assert_launcher_under herdr "$managed_root/herdr"
    assert_version herdr 'herdr v2.0.0'
    grep -qx 'version=herdr v2.0.0' "$state_root/herdr.managed" || fail 'Herdr marker did not update'
    run_monolith list >"$case_root/list.log"
    grep -Eq '^AI coding +Herdr +installed' "$case_root/list.log" || fail 'adopted Herdr is not installed'
    assert_user_data_preserved
    assert_no_temp_leaks
}

# A standalone copy that replaced a managed launcher can be adopted as well.
test_replaced_launcher_adoption() {
    run_monolith install tea
    rm -- "$bin_dir/tea"
    cp -- "$fixtures/v1.0.0/tea" "$bin_dir/tea"
    release_version=v2.0.0
    run_monolith __action adopt tea
    assert_launcher_under tea "$managed_root/tea"
    assert_version tea 'tea v2.0.0'
    grep -qx 'version=2.0.0' "$state_root/tea.managed" || fail 'Tea marker did not update'
    assert_no_temp_leaks
}

# Adoption is published before the update starts, so a failed download leaves
# the adopted copy working in the managed layout and ready to update later.
test_adopted_copy_survives_failed_update() {
    cp -- "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    mkdir -p "$state_root"
    printf 'version=herdr 0.9.0\nsource=https://herdr.dev/install.sh\n' >"$state_root/herdr.managed"
    release_version=v2.0.0
    fail_download_match=herdr.dev/install.sh
    expect_failure __action adopt herdr
    assert_launcher_under herdr "$managed_root/herdr"
    assert_version herdr 'herdr v1.0.0'
    grep -qx 'version=herdr v1.0.0' "$state_root/herdr.managed" || fail 'adopted version was not recorded'
    assert_no_temp_leaks
    fail_download_match=
    run_monolith update herdr
    assert_version herdr 'herdr v2.0.0'
}

test_adoption_refuses_unusable_copies() {
    mkdir -p "$state_root"
    printf 'version=herdr 0.9.0\nsource=https://herdr.dev/install.sh\n' >"$state_root/herdr.managed"
    cp -- "$state_root/herdr.managed" "$case_root/marker-before"
    # A copy that does not run is left alone.
    cp -- "$fixtures/v9.9.9/herdr" "$bin_dir/herdr"
    expect_failure __action adopt herdr
    assert_file_equals "$fixtures/v9.9.9/herdr" "$bin_dir/herdr"
    # So is a launcher that links to a program elsewhere.
    rm -- "$bin_dir/herdr"
    ln -s "$fixtures/v1.0.0/herdr" "$bin_dir/herdr"
    expect_failure __action adopt herdr
    [ "$(readlink -- "$bin_dir/herdr")" = "$fixtures/v1.0.0/herdr" ] || fail 'linked Herdr launcher was replaced'
    assert_file_equals "$case_root/marker-before" "$state_root/herdr.managed"
    assert_absent "$managed_root/herdr"
    [ ! -s "$case_root/curl.log" ] || fail 'refused adoption downloaded files'
    assert_no_temp_leaks
}

wait_for_file() {
    local path="$1" tries=0
    while [ ! -e "$path" ]; do
        [ "$tries" -lt 400 ] || fail "timed out waiting for $path"
        sleep 0.05
        tries=$((tries + 1))
    done
}

# Start the manager as its own process group so a signal reaches every child.
start_background() {
    set -m
    monolith_env
    "${monolith_command[@]}" "$@" >"$case_root/background.log" 2>&1 &
    background_pid=$!
    set +m
}

finish_background() {
    background_status=0
    wait "$background_pid" || background_status=$?
}

test_overlapping_mutation_is_locked() {
    block_file="$case_root/release-herdr"
    start_background install herdr
    wait_for_file "$block_file.started"
    block_file=
    expect_failure install tea
    grep -Fq 'Another Monolith software operation is running.' "$case_root/expected-failure.log" ||
        fail 'lock conflict was not reported'
    assert_absent "$bin_dir/tea"
    if grep -q gitea "$case_root/curl.log"; then fail 'locked action downloaded files'; fi
    : >"$case_root/release-herdr"
    finish_background
    [ "$background_status" -eq 0 ] || fail "first action failed: $(cat "$case_root/background.log")"
    assert_version herdr 'herdr v1.0.0'
    [ -f "$state_root/.lock" ] || fail 'lock file was unlinked'
    run_monolith install tea
    assert_version tea 'tea v1.0.0'
    assert_no_temp_leaks
}

test_interrupt_rolls_back_and_cancels_batch() {
    seed_user_data "$case_home/.claude/settings.json"
    run_monolith install claude tea
    cp -- "$state_root/claude.managed" "$case_root/claude-marker-before"
    cp -- "$state_root/tea.managed" "$case_root/tea-marker-before"
    : >"$case_root/curl.log"
    release_version=v2.0.0
    block_file="$case_root/never"
    start_background update claude tea
    wait_for_file "$block_file.started"
    kill -INT -- "-$background_pid"
    finish_background
    [ "$background_status" -eq 130 ] || fail "interrupted batch exited $background_status"
    grep -Eq '^  Claude Code +Cancelled' "$case_root/background.log" || fail 'cancellation not reported'
    grep -Eq '^  Tea +Not run' "$case_root/background.log" || fail 'later item was not skipped'
    if grep -q gitea "$case_root/curl.log"; then fail 'cancelled batch continued to Tea'; fi
    block_file=
    assert_version claude 'claude v1.0.0'
    assert_absent "$case_root/data/claude/versions/v2.0.0"
    assert_file_equals "$case_root/claude-marker-before" "$state_root/claude.managed"
    assert_version tea 'tea v1.0.0'
    assert_file_equals "$case_root/tea-marker-before" "$state_root/tea.managed"
    assert_user_data_preserved
    assert_no_temp_leaks
}

test_terminate_cleans_staging() {
    run_monolith install herdr
    cp -- "$state_root/herdr.managed" "$case_root/marker-before"
    release_version=v2.0.0
    block_file="$case_root/never"
    start_background update herdr
    wait_for_file "$block_file.started"
    kill -TERM -- "-$background_pid"
    finish_background
    [ "$background_status" -eq 143 ] || fail "terminated update exited $background_status"
    block_file=
    assert_version herdr 'herdr v1.0.0'
    assert_file_equals "$case_root/marker-before" "$state_root/herdr.managed"
    assert_no_temp_leaks
}

# Prism Launcher is the Flathub Flatpak, installed for the user only.
test_prism_lifecycle() {
    local data="$case_home/.var/app/$prism_id/data/PrismLauncher"
    seed_user_data "$data/instances/Vanilla/instance.cfg" "$data/accounts.json"
    assert_prism_listed 'not installed +-'
    run_monolith install prismlauncher
    assert_flatpak_called "install --user --noninteractive --assumeyes $prism_ref"
    [ "$(prism_installations)" = '{"user": "11.1.1"}' ] || fail "unexpected installations: $(prism_installations)"
    grep -qx 'version=11.1.1' "$state_root/prismlauncher.managed" || fail 'Prism Launcher marker has the wrong version'
    grep -qx "source=$prism_ref" "$state_root/prismlauncher.managed" || fail 'Prism Launcher marker has the wrong source'
    assert_prism_listed 'installed +11\.1\.1'

    # Updating everything updates Prism Launcher through Flatpak beside other
    # tools; Tea has no newer release, so it is left alone.
    run_monolith install tea
    flatpak_state '{"flathub": {"org.prismlauncher.PrismLauncher": "11.2.0"}}'
    forget_flatpak_calls
    run_monolith update >"$case_root/update.log"
    grep -Eq '^  Tea +Up to date$' "$case_root/update.log" || fail 'Tea was not reported up to date'
    grep -Eq '^  Prism Launcher +Updated' "$case_root/update.log" || fail 'Prism Launcher was not updated'
    assert_flatpak_called "update --user --noninteractive --assumeyes $prism_id"
    grep -qx 'version=11.2.0' "$state_root/prismlauncher.managed" || fail 'Prism Launcher marker did not update'
    assert_prism_listed 'installed +11\.2\.0'

    # Another updater, such as monolith update's Flatpak step, can update it first;
    # Monolith then reports it current and records the version it finds.
    flatpak_state '{"flathub": {"org.prismlauncher.PrismLauncher": "11.3.0"}, "apps": {"org.prismlauncher.PrismLauncher": {"user": "11.3.0"}}}'
    run_monolith update prismlauncher >"$case_root/update.log"
    grep -Eq '^  Prism Launcher +Up to date$' "$case_root/update.log" || fail 'current Prism Launcher was not reported up to date'
    grep -qx 'version=11.3.0' "$state_root/prismlauncher.managed" || fail 'Prism Launcher marker did not record 11.3.0'

    # Removal uninstalls the app without --delete-data, so its data stays.
    run_monolith remove prismlauncher >"$case_root/remove.log"
    assert_flatpak_called "uninstall --user --noninteractive --assumeyes $prism_id"
    grep -Fq 'Instances, worlds, accounts, and settings were kept.' "$case_root/remove.log" ||
        fail 'removal did not say what it kept'
    assert_absent "$state_root/prismlauncher.managed"
    [ "$(prism_installations)" = '{}' ] || fail "Prism Launcher is still installed: $(prism_installations)"
    assert_prism_listed 'not installed +-'
    assert_user_data_preserved
    assert_flatpak_modelled
    assert_no_temp_leaks
}

test_prism_adopts_user_copy() {
    flatpak_state '{"apps": {"org.prismlauncher.PrismLauncher": {"user": "11.0.0"}}}'
    assert_prism_listed 'external +11\.0\.0'
    run_monolith install prismlauncher >"$case_root/install.log"
    grep -Fq '(1/1) Prism Launcher — Adopt and update' "$case_root/install.log" || fail 'adoption was not announced'
    assert_flatpak_called "update --user --noninteractive --assumeyes $prism_id"
    if grep -q '^install ' "$case_root/flatpak-calls.log"; then
        fail 'adoption installed a second copy'
    fi
    [ "$(prism_installations)" = '{"user": "11.1.1"}' ] || fail "unexpected installations: $(prism_installations)"
    grep -qx 'version=11.1.1' "$state_root/prismlauncher.managed" || fail 'adopted Prism Launcher was not recorded'
    assert_prism_listed 'installed +11\.1\.1'
    assert_flatpak_modelled
}

# A system-wide copy updates with the system's Flatpaks and is never duplicated.
test_prism_leaves_system_copy_alone() {
    flatpak_state '{"apps": {"org.prismlauncher.PrismLauncher": {"system": "11.1.1"}}}'
    assert_prism_listed 'external +11\.1\.1'
    expect_failure install prismlauncher
    assert_failure_reported "Prism Launcher"
    grep -Fq 'already installed system-wide' "$case_root/expected-failure.log" ||
        fail 'the refusal did not explain the system-wide copy'
    assert_absent "$state_root/prismlauncher.managed"

    # A record of a per-user copy that a system-wide one has since replaced.
    write_prism_marker 11.0.0
    assert_prism_listed 'needs repair +recorded 11\.0\.0'
    expect_failure update prismlauncher
    assert_failure_reported "Prism Launcher"
    grep -Fq 'Run monolith remove prismlauncher' "$case_root/expected-failure.log" ||
        fail 'the refusal did not say how to drop the record'
    run_monolith remove prismlauncher >"$case_root/remove.log"
    grep -Fq 'already uninstalled for your account' "$case_root/remove.log" || fail 'removal did not explain itself'
    assert_absent "$state_root/prismlauncher.managed"
    [ "$(prism_installations)" = '{"system": "11.1.1"}' ] || fail "the system-wide copy changed: $(prism_installations)"
    assert_no_flatpak_changes
    assert_flatpak_modelled
}

test_prism_repair_and_failures() {
    # A recorded copy that was uninstalled elsewhere is reinstalled by Repair.
    write_prism_marker 11.0.0
    assert_prism_listed 'needs repair +recorded 11\.0\.0'
    run_monolith install prismlauncher >"$case_root/install.log"
    grep -Fq '(1/1) Prism Launcher — Repair' "$case_root/install.log" || fail 'repair was not announced'
    assert_flatpak_called "install --user --noninteractive --assumeyes $prism_ref"
    grep -qx 'version=11.1.1' "$state_root/prismlauncher.managed" || fail 'repair was not recorded'

    # Failed updates and removals keep the record so they can be retried.
    cp -- "$state_root/prismlauncher.managed" "$case_root/marker-before"
    flatpak_state '{"flathub": {"org.prismlauncher.PrismLauncher": "11.2.0"}, "faults": {"app-update": "fail"}}'
    expect_failure update prismlauncher
    assert_failure_reported "Prism Launcher"
    assert_file_equals "$case_root/marker-before" "$state_root/prismlauncher.managed"
    for fault in fail partial; do
        flatpak_state "{\"faults\": {\"app-uninstall\": \"$fault\"}}"
        expect_failure remove prismlauncher
        assert_failure_reported "Prism Launcher"
        grep -Fq 'kept its record so the removal can be retried' "$case_root/expected-failure.log" ||
            fail "a $fault removal did not keep the record"
        assert_file_equals "$case_root/marker-before" "$state_root/prismlauncher.managed"
    done
    [ "$(prism_installations)" = '{"user": "11.1.1"}' ] || fail "unexpected installations: $(prism_installations)"

    # A failed fresh installation records nothing.
    flatpak_state '{"apps": {}, "faults": {"app-install": "fail"}}'
    rm -f -- "$state_root/prismlauncher.managed"
    expect_failure install prismlauncher
    assert_failure_reported "Prism Launcher"
    assert_absent "$state_root/prismlauncher.managed"
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# A failing Flatpak never breaks listing and never loses Monolith's record.
test_prism_with_broken_flatpak() {
    flatpak_state '{"apps": {"org.prismlauncher.PrismLauncher": {"user": "11.1.1"}}, "faults": {"flatpak": "broken"}}'
    assert_prism_listed 'not installed +-'
    write_prism_marker 11.1.1
    cp -- "$state_root/prismlauncher.managed" "$case_root/marker-before"
    assert_prism_listed 'needs repair +recorded 11\.1\.1'
    expect_failure install prismlauncher
    assert_failure_reported "Prism Launcher"
    expect_failure remove prismlauncher
    assert_failure_reported "Prism Launcher"
    assert_file_equals "$case_root/marker-before" "$state_root/prismlauncher.managed"
    assert_flatpak_modelled
}

# Moonfin is the Flatpak bundle of its latest GitHub release, installed for the
# user only. Flatpak cannot update the bundle, so Monolith does.
test_moonfin_lifecycle() {
    local data="$case_home/.var/app/$moonfin_id"
    seed_user_data "$data/config/settings.json" "$data/data/downloads/episode.mkv"
    assert_moonfin_listed 'not installed +-'
    run_monolith install moonfin
    assert_moonfin_installations '{"user": "1.0.0"}'
    grep -qx 'version=1.0.0' "$state_root/moonfin.managed" || fail 'Moonfin marker has the wrong version'
    grep -qx "source=$(moonfin_url 1.0.0)" "$state_root/moonfin.managed" || fail 'Moonfin marker has the wrong source'
    assert_moonfin_listed 'installed +1\.0\.0'

    # Without a newer release, an update downloads nothing and changes nothing.
    : >"$case_root/curl.log"
    forget_flatpak_calls
    run_monolith update >"$case_root/update.log"
    grep -Eq '^  Moonfin +Up to date$' "$case_root/update.log" || fail 'current Moonfin was not reported up to date'
    if grep -Fq '.flatpak' "$case_root/curl.log"; then fail 'updating a current Moonfin downloaded it again'; fi
    assert_no_flatpak_changes

    # The installed copy decides, not the record: a copy updated by hand is
    # recorded without a download, and an older copy is updated.
    release_version=v2.0.0
    flatpak_state '{"apps": {"org.moonfin.linux": {"user": "2.0.0"}}}'
    run_monolith update moonfin >"$case_root/update.log"
    grep -Eq '^  Moonfin +Up to date$' "$case_root/update.log" || fail 'a hand-updated Moonfin was not up to date'
    grep -qx 'version=2.0.0' "$state_root/moonfin.managed" || fail 'Moonfin marker did not record 2.0.0'
    if grep -Fq '.flatpak' "$case_root/curl.log"; then fail 'updating a current Moonfin downloaded it again'; fi
    flatpak_state '{"apps": {"org.moonfin.linux": {"user": "1.0.0"}}}'
    run_monolith update >"$case_root/update.log"
    grep -Eq '^  Moonfin +Updated$' "$case_root/update.log" || fail 'an older Moonfin was not updated'
    assert_moonfin_installations '{"user": "2.0.0"}'
    grep -qx "source=$(moonfin_url 2.0.0)" "$state_root/moonfin.managed" || fail 'Moonfin marker has the wrong source'

    # Installing again leaves the newest release alone: reinstalling the commit
    # Flatpak has while Moonfin runs would leave Flatpak unable to remove it.
    : >"$case_root/curl.log"
    forget_flatpak_calls
    run_monolith install moonfin >"$case_root/install.log"
    grep -Eq '^  Moonfin +Up to date$' "$case_root/install.log" || fail 'installing a current Moonfin was not up to date'
    if grep -Fq '.flatpak' "$case_root/curl.log"; then fail 'installing a current Moonfin downloaded it again'; fi
    assert_no_flatpak_changes
    assert_moonfin_installations '{"user": "2.0.0"}'

    # Removal uninstalls the app without its data in ~/.var/app.
    run_monolith remove moonfin >"$case_root/remove.log"
    grep -Fq 'Servers, sign-ins, settings, and downloads were kept.' "$case_root/remove.log" ||
        fail 'removal did not say what it kept'
    assert_absent "$state_root/moonfin.managed"
    assert_moonfin_installations '{}'
    assert_moonfin_listed 'not installed +-'
    assert_user_data_preserved
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# Nothing is installed from a bundle without a matching GitHub digest, and a
# failed update keeps the installed release and Monolith's record.
test_moonfin_refuses_unverified_bundles() {
    local mode
    for mode in missing wrong; do
        digest_mode="$mode"
        expect_failure install moonfin
        assert_failure_reported Moonfin
        assert_absent "$state_root/moonfin.managed"
    done
    grep -Fq 'failed its SHA256 check' "$case_root/expected-failure.log" || fail 'the checksum failure was not explained'
    assert_moonfin_installations '{}'
    assert_no_flatpak_changes

    digest_mode=normal
    run_monolith install moonfin
    cp -- "$state_root/moonfin.managed" "$case_root/marker-before"
    release_version=v2.0.0
    digest_mode=wrong
    expect_failure update moonfin
    assert_failure_reported Moonfin
    digest_mode=normal
    flatpak_state '{"faults": {"bundle-install": "fail"}}'
    expect_failure update moonfin
    assert_failure_reported Moonfin
    grep -Fq 'Flatpak kept the installed version' "$case_root/expected-failure.log" ||
        fail 'the failed update did not say that Flatpak kept the installed version'
    assert_file_equals "$case_root/marker-before" "$state_root/moonfin.managed"
    assert_moonfin_installations '{"user": "1.0.0"}'
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# The bundle names its GNOME runtime but no repository for it. Flatpak takes it
# from the system's Flatpaks, or else from Flathub, which Monolith adds for the
# user only when no Flathub remote exists.
test_moonfin_runtime_sources() {
    flatpak_state '{"runtimes": {"system": []}}'
    run_monolith install moonfin
    assert_moonfin_installations '{"user": "1.0.0"}'
    [ "$(flatpak_model user_remotes)" = '{"flathub": "https://dl.flathub.org/repo/"}' ] ||
        fail "Flathub was not added for the user: $(flatpak_model user_remotes)"
    [ "$(flatpak_model runtimes)" = '{"system": [], "user": ["org.gnome.Platform/x86_64/50"]}' ] ||
        fail "the runtime was not installed for the user: $(flatpak_model runtimes)"
    run_monolith remove moonfin

    # An existing Flathub remote is left as it is.
    flatpak_state '{"runtimes": {"system": []}, "user_remotes": {"flathub": "https://dl.flathub.org/repo/"}}'
    forget_flatpak_calls
    run_monolith install moonfin
    assert_moonfin_installations '{"user": "1.0.0"}'
    flatpak_calls >"$case_root/flatpak-calls.log"
    if grep -q '^remote-add ' "$case_root/flatpak-calls.log"; then fail 'an existing Flathub remote was added again'; fi
    run_monolith remove moonfin

    # With the runtime on the system, Flathub is not needed, so failing to add it only warns.
    flatpak_state '{"runtimes": {"system": ["org.gnome.Platform/x86_64/50"]}, "user_remotes": {}, "faults": {"remote-add": "fail"}}'
    run_monolith install moonfin >"$case_root/install.log" 2>&1
    grep -Fq 'Flathub could not be added for your account' "$case_root/install.log" ||
        fail 'the failure to add Flathub was not reported'
    assert_moonfin_installations '{"user": "1.0.0"}'
    assert_flatpak_modelled
}

# A system-wide Moonfin is left alone, a per-user copy is adopted, and a
# recorded copy that was uninstalled elsewhere is repaired.
test_moonfin_existing_copies() {
    flatpak_state '{"apps": {"org.moonfin.linux": {"system": "0.9.0"}}}'
    assert_moonfin_listed 'external +0\.9\.0'
    expect_failure install moonfin
    assert_failure_reported Moonfin
    grep -Fq 'already installed system-wide' "$case_root/expected-failure.log" ||
        fail 'the refusal did not explain the system-wide copy'
    assert_absent "$state_root/moonfin.managed"
    mkdir -p "$state_root"
    printf 'version=0.9.0\nsource=%s\n' "$(moonfin_url 0.9.0)" >"$state_root/moonfin.managed"
    expect_failure update moonfin
    assert_failure_reported Moonfin
    grep -Fq 'Run monolith remove moonfin' "$case_root/expected-failure.log" ||
        fail 'the refusal did not say how to drop the record'
    [ ! -s "$case_root/curl.log" ] || fail 'a refused action contacted GitHub'
    assert_moonfin_installations '{"system": "0.9.0"}'
    assert_no_flatpak_changes
    rm -- "$state_root/moonfin.managed"

    flatpak_state '{"apps": {"org.moonfin.linux": {"user": "0.9.0"}}}'
    assert_moonfin_listed 'external +0\.9\.0'
    run_monolith install moonfin >"$case_root/install.log"
    grep -Fq '(1/1) Moonfin — Adopt and update' "$case_root/install.log" || fail 'adoption was not announced'
    assert_moonfin_installations '{"user": "1.0.0"}'
    grep -qx 'version=1.0.0' "$state_root/moonfin.managed" || fail 'adopted Moonfin was not recorded'

    flatpak_state '{"apps": {}}'
    assert_moonfin_listed 'needs repair +recorded 1\.0\.0'
    run_monolith install moonfin >"$case_root/install.log"
    grep -Fq '(1/1) Moonfin — Repair' "$case_root/install.log" || fail 'repair was not announced'
    assert_moonfin_installations '{"user": "1.0.0"}'
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# The Crafting Apps tag their releases v1.0.0, but their bundles and the
# version Flatpak reports say 1.0.0. A current copy must count as up to date:
# Flatpak refuses to install the commit it already has.
test_photocraft_lifecycle() {
    local id=ai.storyteller.photocraft
    local release=https://github.com/storytold/photocraft/releases/download
    run_monolith install photocraft
    [ "$(app_installations "$id")" = '{"user": "1.0.0"}' ] ||
        fail "unexpected PhotoCraft installations: $(app_installations "$id")"
    grep -qx 'version=1.0.0' "$state_root/photocraft.managed" || fail 'PhotoCraft marker has the wrong version'
    grep -qx "source=$release/v1.0.0/photocraft-1.0.0-linux-x86_64.flatpak" "$state_root/photocraft.managed" ||
        fail 'PhotoCraft marker has the wrong source'
    assert_listed 'Crafting Apps' PhotoCraft 'installed +1\.0\.0'

    : >"$case_root/curl.log"
    forget_flatpak_calls
    run_monolith update photocraft >"$case_root/update.log"
    grep -Eq '^  PhotoCraft +Up to date$' "$case_root/update.log" || fail 'current PhotoCraft was not reported up to date'
    if grep -Fq '.flatpak' "$case_root/curl.log"; then fail 'updating a current PhotoCraft downloaded it again'; fi
    assert_no_flatpak_changes

    release_version=v2.0.0
    run_monolith update photocraft >"$case_root/update.log"
    grep -Eq '^  PhotoCraft +Updated$' "$case_root/update.log" || fail 'an older PhotoCraft was not updated'
    [ "$(app_installations "$id")" = '{"user": "2.0.0"}' ] ||
        fail "PhotoCraft was not updated: $(app_installations "$id")"
    grep -qx 'version=2.0.0' "$state_root/photocraft.managed" || fail 'PhotoCraft marker did not record 2.0.0'
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# Flathub carries only Fluxer's stable channel, so Fluxer Canary installs from
# Fluxer's own repository. The two channels are separate apps side by side.
test_fluxer_channels() {
    flatpak_state '{"flathub": {"app.fluxer.Fluxer": "2026.1004.10845", "app.fluxer.FluxerCanary": "2026.1007.194714"}}'
    assert_listed Communication 'Fluxer Canary' 'not installed +-'
    run_monolith install fluxer fluxer-canary
    assert_flatpak_called 'install --user --noninteractive --assumeyes https://dl.flathub.org/repo/appstream/app.fluxer.Fluxer.flatpakref'
    assert_flatpak_called 'install --user --noninteractive --assumeyes https://pkgs.fluxer.com/flatpak/fluxer-canary.flatpakref'
    assert_listed Communication Fluxer 'installed +2026\.1004\.10845'
    assert_listed Communication 'Fluxer Canary' 'installed +2026\.1007\.194714'

    flatpak_state '{"flathub": {"app.fluxer.Fluxer": "2026.1004.10845", "app.fluxer.FluxerCanary": "2026.1008.10000"}}'
    run_monolith update >"$case_root/update.log"
    grep -Eq '^  Fluxer +Up to date$' "$case_root/update.log" || fail 'current Fluxer was not reported up to date'
    grep -Eq '^  Fluxer Canary +Updated$' "$case_root/update.log" || fail 'Fluxer Canary was not updated'
    run_monolith remove fluxer-canary
    [ "$(app_installations app.fluxer.FluxerCanary)" = '{}' ] || fail 'Fluxer Canary is still installed'
    [ "$(app_installations app.fluxer.Fluxer)" = '{"user": "2026.1004.10845"}' ] ||
        fail "removing Fluxer Canary changed Fluxer: $(app_installations app.fluxer.Fluxer)"
    assert_flatpak_modelled
}

sunshine_id=dev.lizardbyte.app.Sunshine
sunshine_unit='app-dev.lizardbyte.app.Sunshine.service'

# Sunshine from Flathub, with a deployment that holds its login service.
sunshine_case() {
    local deploy="$case_root/deploy/$sunshine_id"
    sunshine_source="$deploy/files/share/sunshine/systemd/user/$sunshine_unit"
    sunshine_target="$case_root/config/systemd/user/$sunshine_unit"
    sunshine_conf="$case_root/etc/modules-load.d/60-sunshine.conf"
    mkdir -p "$(dirname -- "$sunshine_source")"
    printf '[Service]\nExecStart=flatpak run --command=sunshine %s\n' "$sunshine_id" >"$sunshine_source"
    flatpak_state "{\"flathub\": {\"$sunshine_id\": \"2026.906.222525\"}, \"locations\": {\"$sunshine_id\": \"$deploy\"}}"
}

assert_host_called() {
    grep -Fxq -- "$1" "$case_root/host.log" || fail "not run: $1; ran: $(tr '\n' ';' <"$case_root/host.log")"
}

assert_no_sudo() {
    if grep -q '^sudo ' "$case_root/host.log"; then fail "unexpected sudo: $(grep '^sudo ' "$case_root/host.log")"; fi
}

assert_sunshine_conf() {
    printf '# Sunshine needs uhid for descriptor-driven gamepad emulation\nuhid\n' >"$case_root/expected-conf"
    assert_file_equals "$case_root/expected-conf" "$sunshine_conf"
}

# Install sets up what Sunshine's own additional-install.sh would, except the
# udev rule the image ships: the login service, left off, and uhid at boot.
# Updates never ask for a password.
test_sunshine_lifecycle() {
    sunshine_case
    seed_user_data "$case_home/.var/app/$sunshine_id/config/sunshine/sunshine_state.json"
    assert_listed Gaming Sunshine 'not installed +-'
    run_monolith install sunshine >"$case_root/install.log"
    assert_flatpak_called "install --user --noninteractive --assumeyes https://dl.flathub.org/repo/appstream/$sunshine_id.flatpakref"
    assert_file_equals "$sunshine_source" "$sunshine_target"
    assert_sunshine_conf
    grep -Eq "^sudo install -D -m 0644 -- .*/60-sunshine.conf $sunshine_conf\$" "$case_root/host.log" ||
        fail 'uhid was not set up with sudo'
    assert_host_called 'sudo modprobe uhid'
    assert_host_called 'modprobe uhid'
    assert_host_called 'systemctl --user daemon-reload'
    grep -Fxq '  systemctl --user enable --now app-dev.lizardbyte.app.Sunshine' "$case_root/install.log" ||
        fail 'install did not say how to start Sunshine at login'
    if grep -q -- '--user enable' "$case_root/host.log"; then fail 'install turned the login service on'; fi
    assert_listed Gaming Sunshine 'installed +2026\.906\.222525'

    # An update copies a changed login service, never asks for a password,
    # and only warns when uhid isn't set up.
    : >"$case_root/host.log"
    printf '# changed upstream\n' >>"$sunshine_source"
    rm -- "$sunshine_conf"
    flatpak_state '{"flathub": {"dev.lizardbyte.app.Sunshine": "2026.914.233613"}}'
    run_monolith update >"$case_root/update.log" 2>&1
    grep -Eq '^  Sunshine +Updated$' "$case_root/update.log" || fail 'Sunshine was not updated'
    assert_file_equals "$sunshine_source" "$sunshine_target"
    grep -Fq 'Controller support for Sunshine is off. Run monolith install sunshine' "$case_root/update.log" ||
        fail 'the update did not warn about controller support'
    if grep -Fq 'enable --now' "$case_root/update.log"; then fail 'the update repeated the login hint'; fi
    assert_no_sudo
    assert_absent "$sunshine_conf"

    # Installing again restores it, even with the newest release.
    run_monolith install sunshine >"$case_root/install.log"
    assert_sunshine_conf

    # An update with everything in place changes nothing on the host.
    : >"$case_root/host.log"
    run_monolith update sunshine >"$case_root/update.log" 2>&1
    grep -Eq '^  Sunshine +Up to date$' "$case_root/update.log" || fail 'current Sunshine was not up to date'
    if grep -q '^Warning' "$case_root/update.log"; then fail "unexpected warning: $(cat "$case_root/update.log")"; fi
    [ ! -s "$case_root/host.log" ] || fail "the update touched the host: $(cat "$case_root/host.log")"

    # Removal stops and removes the service, uninstalls the app and drops the
    # boot setting, keeping Sunshine's data.
    : >"$case_root/host.log"
    run_monolith remove sunshine >"$case_root/remove.log"
    assert_host_called "systemctl --user stop $sunshine_unit"
    assert_host_called "systemctl --user disable $sunshine_unit"
    assert_host_called "sudo rm -f -- $sunshine_conf"
    assert_absent "$sunshine_target"
    assert_absent "$sunshine_conf"
    assert_absent "$state_root/sunshine.managed"
    [ "$(app_installations "$sunshine_id")" = '{}' ] || fail "Sunshine is still installed: $(app_installations "$sunshine_id")"
    grep -Fq 'Sign-in, paired devices, app list, and settings were kept.' "$case_root/remove.log" ||
        fail 'removal did not say what it kept'
    assert_user_data_preserved
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# Without the password, Sunshine still installs, for mouse and keyboard. A
# changed boot file is left alone, and a failed uninstall keeps the service
# and the boot setting for the retry.
test_sunshine_without_password() {
    sunshine_case
    sudo_fail=1
    run_monolith install sunshine >"$case_root/install.log" 2>&1
    grep -Eq '^  Sunshine +Installed$' "$case_root/install.log" || fail 'Sunshine was not installed'
    grep -Fq 'Controller support for Sunshine is off, because' "$case_root/install.log" || fail 'the missing password was not explained'
    assert_absent "$sunshine_conf"
    if grep -q '^modprobe ' "$case_root/host.log"; then fail 'modprobe ran without the password'; fi
    assert_file_equals "$sunshine_source" "$sunshine_target"

    sudo_fail=
    run_monolith install sunshine >"$case_root/install.log"
    assert_sunshine_conf
    flatpak_state '{"faults": {"app-uninstall": "fail"}}'
    expect_failure remove sunshine
    assert_failure_reported Sunshine
    [ -f "$sunshine_target" ] || fail 'a failed removal deleted the login service'
    assert_sunshine_conf

    flatpak_state '{"faults": {}}'
    printf 'uhid\nuinput\n' >"$sunshine_conf"
    : >"$case_root/host.log"
    run_monolith remove sunshine >"$case_root/remove.log"
    assert_no_sudo
    [ "$(cat "$sunshine_conf")" = $'uhid\nuinput' ] || fail 'a changed boot file was removed'
    assert_absent "$sunshine_target"
    assert_flatpak_modelled
}

# Without a login service in the Flatpak, install warns and goes on.
test_sunshine_without_service() {
    sunshine_case
    rm -- "$sunshine_source"
    run_monolith install sunshine >"$case_root/install.log" 2>&1
    grep -Fq 'has no login service where Monolith expects it' "$case_root/install.log" || fail 'the missing service was not reported'
    assert_absent "$sunshine_target"
    assert_sunshine_conf
    assert_listed Gaming Sunshine 'installed +2026\.906\.222525'
}

# Plezy is the Flatpak bundle of its latest GitHub release. Its tags have no
# v, and its bundle has the same name in every release.
test_plezy_lifecycle() {
    local id=com.edde746.plezy release=https://github.com/edde746/plezy/releases/download
    seed_user_data "$case_home/.var/app/$id/config/servers.json"
    assert_listed Media Plezy 'not installed +-'
    run_monolith install plezy
    [ "$(app_installations "$id")" = '{"user": "1.0.0"}' ] || fail "unexpected Plezy installations: $(app_installations "$id")"
    grep -qx "source=$release/1.0.0/plezy-linux-x64.flatpak" "$state_root/plezy.managed" ||
        fail 'Plezy marker has the wrong source'
    assert_listed Media Plezy 'installed +1\.0\.0'

    : >"$case_root/curl.log"
    forget_flatpak_calls
    run_monolith update plezy >"$case_root/update.log"
    grep -Eq '^  Plezy +Up to date$' "$case_root/update.log" || fail 'current Plezy was not reported up to date'
    if grep -Fq '.flatpak' "$case_root/curl.log"; then fail 'updating a current Plezy downloaded it again'; fi
    assert_no_flatpak_changes

    release_version=v2.0.0
    run_monolith update plezy >"$case_root/update.log"
    grep -Eq '^  Plezy +Updated$' "$case_root/update.log" || fail 'an older Plezy was not updated'
    [ "$(app_installations "$id")" = '{"user": "2.0.0"}' ] || fail "Plezy was not updated: $(app_installations "$id")"
    grep -qx "source=$release/2.0.0/plezy-linux-x64.flatpak" "$state_root/plezy.managed" ||
        fail 'Plezy marker has the wrong source'

    run_monolith remove plezy >"$case_root/remove.log"
    grep -Fq 'Servers, sign-ins, settings, and downloads were kept.' "$case_root/remove.log" ||
        fail 'removal did not say what it kept'
    [ "$(app_installations "$id")" = '{}' ] || fail 'Plezy is still installed'
    assert_user_data_preserved
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# Every app has what the catalog shows and the docs explain: a name, a
# description, one category, a way to install it, an entry for what removal
# keeps, an ID in monolith help, a row in monolith list, and a place in
# docs/software.md. A new app that misses one fails here.
# monolith update runs the catalog with MONOLITH_PROGRESS=1 to follow along:
# the apps are named first, curl draws its progress bar into the pipe, and
# Flatpak runs without --noninteractive so it prints how far along it is.
# Without the variable, nothing changes.
test_progress_for_monolith_update() {
    run_monolith install prismlauncher
    run_monolith install tea
    flatpak_state '{"flathub": {"org.prismlauncher.PrismLauncher": "11.2.0"}}'
    forget_flatpak_calls
    : >"$case_root/curl-args.log"
    run_monolith update >"$case_root/plain.log" 2>&1
    if grep -q '^Plan:' "$case_root/plain.log"; then fail 'listed the apps without MONOLITH_PROGRESS'; fi
    if grep -q -- '--progress-bar' "$case_root/curl-args.log"; then fail 'curl drew its bar into a log'; fi
    assert_flatpak_called "update --user --noninteractive --assumeyes $prism_id"

    release_version=v2.0.0
    flatpak_state '{"flathub": {"org.prismlauncher.PrismLauncher": "11.3.0"}}'
    forget_flatpak_calls
    : >"$case_root/curl-args.log"
    extra_env=(MONOLITH_PROGRESS=1)
    run_monolith update >"$case_root/progress.log" 2>&1
    extra_env=()
    grep -Fxq 'Plan: Tea | Prism Launcher' "$case_root/progress.log" ||
        fail "the apps weren't listed first: $(head -n 3 "$case_root/progress.log")"
    grep -q -- '--progress-bar' "$case_root/curl-args.log" || fail "curl didn't show its progress"
    assert_flatpak_called "update --user --assumeyes $prism_id"
    grep -Eq '^  Tea +Updated' "$case_root/progress.log" || fail 'Tea was not updated'
    grep -Eq '^  Prism Launcher +Updated' "$case_root/progress.log" || fail 'Prism Launcher was not updated'
    grep -qx 'version=11.3.0' "$state_root/prismlauncher.managed" || fail 'Prism Launcher marker did not update'
    assert_flatpak_modelled
    assert_no_temp_leaks
}

test_catalog_entries_are_complete() {
    local tool kind name category id kept description arrays help
    local fallback='settings, authentication, sessions, and project files'
    help="$(run_monolith help)"
    run_monolith list >"$case_root/list.log"
    [ "$(wc -l <"$catalog_table")" -gt 0 ] || fail 'the catalog lists no apps'
    while IFS=$'\t' read -r tool kind name category id kept description arrays; do
        [ "$kind" != none ] || fail "$tool has no way to install it"
        [ -n "$name" ] || fail "$tool has no display name"
        [ "$description" != - ] && [ -n "$description" ] || fail "$name has no description"
        [ "$category" != - ] || fail "$name has no category"
        [ "$arrays" = "$category" ] || fail "$name is in the category lists '$arrays' but its category is '$category'"
        if [ "$kept" = "$fallback" ] && [ "$category" != 'Developer CLIs' ] && [ "$category" != 'AI coding' ]; then
            fail "$name has no entry for what removal keeps"
        fi
        case "$kind" in
            bundle|flathub) [[ "$id" =~ ^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$ ]] || fail "$name has no valid Flatpak ID: $id" ;;
        esac
        grep -Eq "(^| )$tool( |\$)" <<<"$help" || fail "monolith help does not list $tool"
        grep -Eq "^$category +$name +" "$case_root/list.log" || fail "monolith list has no row for $name"
        grep -Eq "^### $name\$|^\| $name( \(\`[a-z]+\`\))? \||^\*\*$category → $name\*\*" "$repo_root/docs/software.md" ||
            fail "docs/software.md has no section or table row for $name"
    done <"$catalog_table"
}

# Every file and link in the case, without the harness's logs and notes.
# ~/.claude.json is Claude Code's own settings file. Its installer writes it,
# and Monolith never deletes it, since it may hold the user's setup.
case_state() {
    (cd "$case_root" && find . \( -path ./tmp -o -name '*.log' -o -name '*.calls' -o -name .lock -o -name mv-failed \
        -o -name 'state-*' -o -name 'marker-*' -o -path ./home/.claude.json \) -prune -o \( -type f -o -type l \) -print | LC_ALL=C sort | while IFS= read -r path; do
        if [ -L "$path" ]; then
            printf '%s -> %s\n' "$path" "$(readlink -- "$path")"
        else
            printf '%s %s\n' "$path" "$(sha256sum <"$path" | cut -c 1-64)"
        fi
    done)
}

assert_case_unchanged() {
    case_state >"$case_root/state-after"
    diff -u "$case_root/state-before" "$case_root/state-after" >&2 || fail "$1"
}

# Make TOOL's sources fail in one way:
#   offline  nothing downloads, and Flatpak can't reach its remotes
#   damaged  downloads arrive changed, so checksums don't match (only apps
#            with a published checksum; official installers have none)
#   refused  downloads work, but the install itself fails: the installer
#            exits with an error, Flatpak fails, or moving files in fails
break_sources() {
    local mode="$1" tool="$2"
    case "$mode" in
        offline)
            fail_download_match='https://'
            flatpak_state '{"faults": {"app-install": "fail", "app-update": "fail", "remote-add": "fail"}}'
            ;;
        damaged)
            corrupt_match='https://'
            flatpak_state '{"faults": {"app-install": "fail", "app-update": "fail"}}'
            ;;
        refused)
            installer_fail="$tool"
            fail_publish_tool="$tool"
            flatpak_state '{"faults": {"app-install": "fail", "app-update": "fail", "bundle-install": "fail"}}'
            ;;
    esac
}

restore_sources() {
    fail_download_match='' corrupt_match='' installer_fail='' fail_publish_tool=''
    rm -f -- "$case_root/mv-failed"
    flatpak_state '{"faults": {}}'
}

failure_modes() {
    case "$(catalog_field "$1" 2)" in
        installer) echo offline refused ;;
        *) echo offline damaged refused ;;
    esac
}

# For a Flathub app, publish VERSION of it on Flathub.
publish_flathub() {
    local id
    id="$(catalog_field "$1" 5)"
    [ "$(catalog_field "$1" 2)" = flathub ] || return 0
    flatpak_state "{\"flathub\": {\"$id\": \"$2\"}}"
}

# A failed install or update of TOOL changes nothing, in every way it can fail:
# a fresh install leaves no trace, and a failed update keeps the installed
# version and Monolith's record. Once its sources work again, it updates.
test_app_failures() {
    local tool="$1" name mode marker
    name="$(catalog_field "$tool" 3)"
    marker="$state_root/$tool.managed"
    # A bundle adds Flathub to the user's sources for its runtime before
    # installing, and keeps it for the retry. Start with Flathub there, so
    # anything else that changes shows up.
    flatpak_state '{"user_remotes": {"flathub": "https://dl.flathub.org/repo/"}}'
    for mode in $(failure_modes "$tool"); do
        publish_flathub "$tool" 1.0.0
        break_sources "$mode" "$tool"
        case_state >"$case_root/state-before"
        expect_failure install "$tool"
        assert_failure_reported "$name"
        assert_case_unchanged "a failed install ($mode) of $name changed files"
        assert_absent "$marker"
        assert_no_temp_leaks
        restore_sources
    done

    publish_flathub "$tool" 1.0.0
    run_monolith install "$tool" >"$case_root/install.log" 2>&1 || {
        cat "$case_root/install.log" >&2
        fail "$name could not be installed with working sources; check the test fixtures"
    }
    cp -- "$marker" "$case_root/marker-installed"
    release_version=v2.0.0
    publish_flathub "$tool" 2.0.0
    for mode in $(failure_modes "$tool"); do
        break_sources "$mode" "$tool"
        case_state >"$case_root/state-before"
        expect_failure update "$tool"
        assert_failure_reported "$name"
        assert_case_unchanged "a failed update ($mode) of $name changed files"
        assert_file_equals "$case_root/marker-installed" "$marker"
        assert_no_temp_leaks
        restore_sources
    done

    run_monolith update "$tool" >"$case_root/update.log" 2>&1
    grep -Eq "^  $name +Updated\$" "$case_root/update.log" || fail "$name did not update once its sources worked"
    if cmp -s -- "$case_root/marker-installed" "$marker"; then fail "$name's record did not change after updating"; fi
    assert_flatpak_modelled
    assert_no_temp_leaks
}

# Gear Lever apps and Ghostty themes download with Python's urllib and have
# their own failure tests in tests/gear-lever-apps.py and tests/ghostty-themes.py.
app_failure_tests=()
while IFS=$'\t' read -r tool kind _; do
    case "$kind" in
        gear-lever|ghostty) ;;
        *) app_failure_tests+=("app_failures:$tool") ;;
    esac
done <"$catalog_table"

passed=0
failed=0
all_tests=(omp_lifecycle omp_unmanaged_launcher omp_replaced_launcher omp_checksum_failure failed_publication
    failed_launcher_publication failed_marker_publication download_failure_cleanup batch_preflight
    empty_update_all apps_no_longer_offered_are_left_alone ghostty_themes_need_ghostty update_skips_current_items
    batch_continues_after_failure tea_lifecycle superfile_lifecycle
    herdr_lifecycle checksum_list_failures bad_archive_and_broken_program
    regular_file_adoption failed_adoption_restores_originals
    claude_broken_launcher_needs_repair native_installers codex_lifecycle_and_inherited_environment
    native_failures_roll_back native_adoption herdr_legacy_launcher herdr_replaced_launcher
    legacy_herdr_adoption replaced_launcher_adoption adopted_copy_survives_failed_update
    adoption_refuses_unusable_copies
    overlapping_mutation_is_locked interrupt_rolls_back_and_cancels_batch terminate_cleans_staging
    prism_lifecycle prism_adopts_user_copy prism_leaves_system_copy_alone prism_repair_and_failures
    prism_with_broken_flatpak moonfin_lifecycle moonfin_refuses_unverified_bundles moonfin_runtime_sources
    moonfin_existing_copies photocraft_lifecycle fluxer_channels progress_for_monolith_update
    sunshine_lifecycle sunshine_without_password sunshine_without_service
    plezy_lifecycle catalog_entries_are_complete "${app_failure_tests[@]}")
# Test names on the command line run only those, such as app_failures:plezy.
selected=("${all_tests[@]}")
[ "$#" -eq 0 ] || selected=("$@")
for test in "${selected[@]}"; do
    # Do not put the subshell in an if condition: that disables Bash errexit
    # throughout the test function and can conceal a failing manager command.
    set +e
    # app_failures:tea runs test_app_failures tea.
    arguments=()
    [[ "$test" != *:* ]] || arguments=("${test#*:}")
    (set -e; setup_case "${test/:/-}"; "test_${test%%:*}" "${arguments[@]}") >"$test_root/$test.log" 2>&1
    result=$?
    set -e
    if [ "$result" -eq 0 ]; then
        printf 'PASS %s\n' "$test"
        passed=$((passed + 1))
    else
        printf 'FAIL %s\n' "$test" >&2
        cat -- "$test_root/$test.log" >&2
        if [ -f "$test_root/${test/:/-}/expected-failure.log" ]; then
            cat -- "$test_root/${test/:/-}/expected-failure.log" >&2
        fi
        failed=$((failed + 1))
    fi
done
printf '%s passed; %s failed\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
