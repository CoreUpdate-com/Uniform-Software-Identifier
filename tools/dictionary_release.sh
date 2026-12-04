#!/usr/bin/env bash
# Keep the dictionary between two daily runs, in the release "dictionary", without
# ever leaving the release without a complete copy.
#
#   tools/dictionary_release.sh restore DB [--bootstrap]
#   tools/dictionary_release.sh publish DB RELEASE_FILES_DIR
#
# Each run publishes a generation: the compressed base cut into parts named
# after the run (usi-<gen>.sqlite.zst.NN, under the 2 GB limit of an asset) and
# its stats (usi-<gen>.stats.json). The pointer usi.sha256 lists them with
# their SHA-256; it is uploaded last. The pointer of the run before is kept as
# usi.previous.sha256, with its files: if the new upload is cut halfway, the
# release still holds yesterday's generation, complete.
#
# restore takes the current generation, else the previous one, checks every
# file against the pointer and the base with "usi verify". With no generation
# at all it stops, unless --bootstrap: then it starts from an empty base and,
# if the release has it, the names ledger (names.tsv.gz), so that a rebuild
# gives the products the names they already had.
#
# Needs gh (GH_REPO set), zstd, sha256sum, split and usi.
set -euo pipefail
RELEASE=${RELEASE:-dictionary}
WORK=${WORK:-out/release-work}
USI=${USI:-usi}

fetch_generation() {  # $1: pointer name. Fills $WORK/gen with the files it lists, checked.
    rm -rf "$WORK/gen" && mkdir -p "$WORK/gen"
    gh release download "$RELEASE" --pattern "$1" --dir "$WORK/gen" 2>/dev/null || return 1
    local name
    while read -r _ name; do
        gh release download "$RELEASE" --pattern "$name" --dir "$WORK/gen" || return 1
    done < "$WORK/gen/$1"
    (cd "$WORK/gen" && sha256sum --quiet -c "$1") || { echo "::warning::$1: files do not match their checksums"; return 1; }
}

unpack() {  # $1: pointer name; $2: database path
    local parts
    parts=$(awk '{print $2}' "$WORK/gen/$1" | grep '\.sqlite\.zst\.' | sort)
    (cd "$WORK/gen" && cat $parts) | zstd -q -d -o "$2" -f
    local stats
    stats=$(awk '{print $2}' "$WORK/gen/$1" | grep '\.stats\.json$' || true)
    if ! $USI verify --db "$2" ${stats:+--stats "$WORK/gen/$stats"}; then
        rm -f "$2"; return 1
    fi
}

restore() {
    local db=$1 bootstrap=${2:-}
    mkdir -p "$(dirname "$db")" "$WORK"
    for pointer in usi.sha256 usi.previous.sha256; do
        if fetch_generation "$pointer" && unpack "$pointer" "$db"; then
            [ "$pointer" = usi.sha256 ] || echo "::warning::the last generation was unusable: restored the one before"
            echo "restored from $pointer"
            rm -rf "$WORK/gen"
            return 0
        fi
    done
    # The first layout: parts usi.sqlite.zst.NN and no pointer (runs before the generations).
    rm -rf "$WORK/gen" && mkdir -p "$WORK/gen"
    if ! gh release download "$RELEASE" --pattern usi.sha256 --dir "$WORK/gen" 2>/dev/null &&
       gh release download "$RELEASE" --pattern 'usi.sqlite.zst.*' --dir "$WORK/gen" 2>/dev/null; then
        (cd "$WORK/gen" && cat $(ls usi.sqlite.zst.* | sort)) | zstd -q -d -o "$db" -f
        if $USI verify --db "$db"; then
            echo "restored from the parts of the first layout"
            rm -rf "$WORK/gen"
            return 0
        fi
        rm -f "$db"
    fi
    if [ "$bootstrap" = "--bootstrap" ]; then
        echo "::warning::starting from an empty dictionary (bootstrap)"
        rm -f "$db"
        if gh release download "$RELEASE" --pattern names.tsv.gz --dir "$WORK" 2>/dev/null; then
            $USI names restore "$WORK/names.tsv.gz" --db "$db"
        fi
        return 0
    fi
    echo "::error::no usable dictionary in the release '$RELEASE'. To start from scratch on purpose, run the workflow with bootstrap=true."
    return 1
}

publish() {
    local db=$1 files=$2
    local gen="g${GITHUB_RUN_ID:-$(date +%s)}-${GITHUB_RUN_ATTEMPT:-1}"
    rm -rf "$WORK/new" "$WORK/usi.previous.sha256" && mkdir -p "$WORK/new"
    $USI stats --db "$db" > "$WORK/new/usi-$gen.stats.json"
    cp "$WORK/new/usi-$gen.stats.json" "$files/stats.json"
    # One file, no write-ahead log next to it.
    python3 -c "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA wal_checkpoint(TRUNCATE)'); c.execute('PRAGMA journal_mode = DELETE'); c.close()" "$db"
    zstd -q -T0 -10 -c "$db" | split -b 1900m -d - "$WORK/new/usi-$gen.sqlite.zst."
    (cd "$WORK/new" && sha256sum usi-"$gen".* > ../usi.sha256)
    gh release view "$RELEASE" >/dev/null 2>&1 || gh release create "$RELEASE" --title "Dictionary" \
        --notes "Updated every day. cpe-usi.tsv.gz: every NVD CPE name and its USI. names.tsv.gz: the product names given so far. Full base: the files listed in usi.sha256; join the .sqlite.zst parts in order, then zstd -d."
    # 1. Today's generation, under new names: nothing published is touched yet.
    gh release upload "$RELEASE" "$WORK"/new/*
    # 2. The current pointer becomes the previous one.
    rm -rf "$WORK/old" && mkdir -p "$WORK/old"
    if gh release download "$RELEASE" --pattern usi.sha256 --dir "$WORK/old" 2>/dev/null; then
        cp "$WORK/old/usi.sha256" "$WORK/usi.previous.sha256"
        gh release upload "$RELEASE" "$WORK/usi.previous.sha256" --clobber
    fi
    # 3. The flat files, then the pointer, last.
    gh release upload "$RELEASE" "$files"/* --clobber
    gh release upload "$RELEASE" "$WORK/usi.sha256" --clobber
    # 4. Generations neither pointer lists, and the parts of the first layout (usi.sqlite.zst.NN).
    local keep
    keep=$(cat "$WORK/usi.sha256" "$WORK/usi.previous.sha256" 2>/dev/null | awk '{print $2}' || true)
    gh release view "$RELEASE" --json assets --jq '.assets[].name' | { grep -E '^usi(-g[0-9]+-[0-9]+)?\.(sqlite\.zst\.[0-9]+|stats\.json)$' || true; } |
        while read -r name; do
            grep -qxF "$name" <<< "$keep" || gh release delete-asset "$RELEASE" "$name" --yes
        done
    rm -rf "$WORK/new" "$WORK/old"
    echo "published generation $gen"
}

case "${1:-}" in
    restore) restore "$2" "${3:-}" ;;
    publish) publish "$2" "$3" ;;
    *) echo "usage: $0 restore DB [--bootstrap] | publish DB RELEASE_FILES_DIR" >&2; exit 2 ;;
esac
