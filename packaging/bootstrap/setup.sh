#!/bin/sh
# SPEC-LOCAL-SETUP: native POSIX preparation; no global Python/Node/package manager.
set -eu
umask 077
export LC_ALL=C
unset TAR_OPTIONS GZIP

fail() { printf 'AgentDeck setup: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "Missing native tool: $1"; }
script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
pins="$script_dir/runtime-pins.tsv"
version=$(cat "$script_dir/runtime-version.txt")
data_dir=${AGENTDECK_HOME:-}
archive=''
print_target=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --version|--data-dir|--pins|--archive)
            [ "$#" -ge 2 ] || fail "Missing value for $1"
            case "$1" in
                --version) version=$2;; --data-dir) data_dir=$2;;
                --pins) pins=$2;; --archive) archive=$2;;
            esac
            shift 2;;
        --print-target) print_target=1; shift;;
        *) fail "Unknown argument: $1";;
    esac
done
os=$(uname -s)
arch=$(uname -m)
case "$os/$arch" in
    Linux/x86_64) target=linux-x86_64-glibc;;
    Darwin/arm64|Darwin/aarch64) target=macos-arm64;;
    Darwin/x86_64) fail "Intel macOS portable runtimes are not supported in AgentDeck 0.5; use a supported native target.";;
    *) fail "Unsupported execution target: $os/$arch. Use a validated native target.";;
esac
if [ "$os" = Linux ]; then
    need getconf
    libc=$(getconf GNU_LIBC_VERSION 2>/dev/null) || fail 'Unsupported libc: Linux runtime requires glibc 2.28 or newer.'
    printf '%s\n' "$libc" | awk '$1=="glibc" {split($2,v,"."); if(v[1]>2 || (v[1]==2 && v[2]>=28)) ok=1} END {exit !ok}' || fail 'Linux runtime requires glibc 2.28 or newer; musl and older glibc are unsupported.'
fi
if [ "$print_target" -eq 1 ]; then printf '%s\n' "$target"; exit 0; fi
case "$version" in ''|*[!a-zA-Z0-9._+-]*|.*) fail 'Invalid version.';; esac
case "$version" in *..*) fail 'Invalid version.';; esac
if [ -z "$data_dir" ]; then
    case "$os" in
        Darwin) data_dir="$HOME/Library/Application Support/AgentDeck";;
        *) data_dir="${XDG_DATA_HOME:-$HOME/.local/share}/agentdeck";;
    esac
fi
for tool in awk tar mkdir mv rm rmdir sleep mktemp chmod cat tr wc cp; do need "$tool"; done
[ -r "$pins" ] || fail 'No trusted runtime pins. Supply reviewed pins for a built runtime.'
pin=$(awk -F '\t' -v v="$version" -v t="$target" '
    /^#/ || NF==0 {next} $1==v && $2==t {if (NF!=5) exit 2; print; n++}
    END {if(n!=1) exit 2}' "$pins") || fail "No unique trusted pin for $version / $target. Build/install the matching candidate."
url=$(printf '%s\n' "$pin" | awk -F '\t' '{print $3}')
expected=$(printf '%s\n' "$pin" | awk -F '\t' '{print $4}')
filename=$(printf '%s\n' "$pin" | awk -F '\t' '{print $5}')
case "$url" in https://github.com/agentdeck/agentdeck/releases/download/*) ;; *) fail 'Runtime pin must use the official AgentDeck HTTPS release location.';; esac
case "$url" in *[![:graph:]]*|*'@'*) fail 'Invalid runtime URL.';; esac
case "$expected" in ''|*[!0-9a-f]*) fail 'Invalid pinned SHA-256.';; esac
[ "${#expected}" -eq 64 ] || fail 'Invalid pinned SHA-256 length.'
case "$filename" in ''|*[!a-zA-Z0-9._+-]*|.*) fail 'Invalid archive filename.';; esac
case "$filename" in *.tar.gz) ;; *) fail 'POSIX runtime must be a .tar.gz archive.';; esac
[ "${url##*/}" = "$filename" ] || fail 'Runtime URL and archive filename differ.'
if command -v sha256sum >/dev/null 2>&1; then hash_tool=sha256sum
elif command -v shasum >/dev/null 2>&1; then hash_tool=shasum
else fail 'Missing native SHA-256 utility (sha256sum or shasum).'; fi
hash_file() {
    if [ "$hash_tool" = sha256sum ]; then sha256sum "$1" | awk '{print $1}'
    else shasum -a 256 "$1" | awk '{print $1}'; fi
}
mkdir -p "$data_dir/runtimes/$version" "$data_dir/locks" || fail 'Data directory is not writable.'
data_dir=$(CDPATH='' cd -- "$data_dir" && pwd -P)
dest="$data_dir/runtimes/$version/$target"
lock="$data_dir/locks/$version-$target.lock"
locked=0
stage=''
pointer=''
cleanup() {
    [ -z "$stage" ] || rm -rf -- "$stage"
    [ -z "$pointer" ] || rm -f -- "$pointer"
    [ "$locked" -eq 0 ] || rmdir "$lock"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
attempt=0
until mkdir "$lock" 2>/dev/null; do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 60 ] || fail 'Installation lock timeout. Check for another setup before removing a stale lock.'
    sleep 1
done
locked=1
validate_runtime() {
    [ -f "$1/VERSION" ] && [ "$(cat "$1/VERSION")" = "$version" ] || return 1
    [ -x "$1/agentdeck" ] && [ -x "$1/python/bin/python3" ] || return 1
    [ -f "$1/runtime-manifest.json" ] || return 1
    "$1/python/bin/python3" -I -B -c 'import agentdeck, yaml, openai, anthropic; import google.genai
if hasattr(agentdeck, "OllamaPlayer"):
    import ollama' >/dev/null 2>&1 || return 1
    report=$("$1/python/bin/python3" -I -B -m agentdeck doctor --json 2>/dev/null) || return 1
    printf '%s\n' "$report" | "$1/python/bin/python3" -I -B -c '
import json, sys
report = json.load(sys.stdin)
assert report["ok"] is True
assert report["data"]["agentdeck_version"] == sys.argv[1]
assert report["data"]["documentation"]["ok"] is True
' "$version" >/dev/null 2>&1
}
if [ -e "$dest" ]; then
    [ -f "$dest/.archive-sha256" ] && [ "$(cat "$dest/.archive-sha256")" = "$expected" ] || fail 'Existing runtime receipt differs from trusted pin; preserve it and inspect the installation.'
    validate_runtime "$dest" || fail 'Existing runtime validation failed; prior files were preserved.'
else
    stage=$(mktemp -d "$data_dir/runtimes/$version/.prepare-$target.XXXXXXXX")
    download="$stage/download.tar.gz"
    if [ -n "$archive" ]; then
        [ -f "$archive" ] || fail 'Local runtime archive is missing.'
        cp -- "$archive" "$download" || fail 'Cannot read local runtime archive.'
    elif command -v curl >/dev/null 2>&1; then
        curl --fail --location --silent --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 600 --output "$download" "$url" 2>/dev/null || fail 'Runtime download failed. Check network access and release availability; no installation was activated.'
    elif command -v wget >/dev/null 2>&1; then
        wget --https-only --timeout=60 --tries=1 -q -O "$download" "$url" || fail 'Runtime download failed. Check network access and release availability; no installation was activated.'
    else fail 'Missing native download tool (curl or wget).'; fi
    [ "$(hash_file "$download")" = "$expected" ] || fail 'Runtime checksum mismatch; rejected archive, prior installation preserved.'
    tar -tzf "$download" > "$stage/members" 2>/dev/null || fail 'Invalid runtime archive.'
    tar -tvzf "$download" > "$stage/types" 2>/dev/null || fail 'Cannot inspect runtime archive types.'
    printf 'probe\n' > "$stage/case-probe"
    case_sensitive=1
    [ ! -e "$stage/CASE-PROBE" ] || case_sensitive=0
    rm -- "$stage/case-probe"
    # Reject links and special members before extraction. The builder dereferences
    # runtime links, so the portable distribution needs only files/directories.
    awk 'substr($0,1,1)!="-" && substr($0,1,1)!="d" {exit 1}' "$stage/types" || fail 'Unsafe archive member type (links and special files are forbidden).'
    awk -v case_sensitive="$case_sensitive" '
      NR==FNR {kinds[FNR]=substr($0,1,1); next}
      BEGIN { n=0 }
      {
        name=$0; sub(/\/$/, "", name)
        if (name=="" || name ~ /[^A-Za-z0-9_+.\/-]/ || name ~ /^\// || name ~ /\/\//) exit 1
        count=split(name, parts, "/")
        for(i=1;i<=count;i++) if(parts[i]=="." || parts[i]==".." || parts[i]=="") exit 1
        if(!case_sensitive) name=tolower(name)
        if(seen[name]++) exit 1
        names[FNR]=name; types[name]=kinds[FNR]
        n++
      }
      END {
        if(n==0) exit 1
        for(j in names) {
          parent=names[j]
          while(sub(/\/[^\/]*$/, "", parent)) if(parent in types && types[parent]!="d") exit 1
        }
      }' "$stage/types" "$stage/members" || fail 'Unsafe archive path, duplicate member, case-insensitive collision, or file/directory conflict. On WSL use a native Linux filesystem for the data directory.'
    mkdir "$stage/runtime"
    tar -xzf "$download" -C "$stage/runtime" || fail 'Runtime extraction failed.'
    validate_runtime "$stage/runtime" || fail 'Bundled interpreter validation failed; prior installation preserved.'
    printf '%s\n' "$expected" > "$stage/runtime/.archive-sha256"
    mv -- "$stage/runtime" "$dest" || fail 'Cannot activate runtime directory.'
fi
pointer=$(mktemp "$data_dir/.current-runtime.XXXXXXXX")
printf '%s\n' "$dest" > "$pointer"
mv -f -- "$pointer" "$data_dir/current-runtime.txt"
pointer=''
printf '%s\n' "$dest/agentdeck"
