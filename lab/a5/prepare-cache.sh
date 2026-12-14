#!/bin/sh
# Writes the lab cache content: prepare-cache.sh <dir> <origin text>
# On main this is benign. The A5 attacker branch (lab/a5-poison) changes this file
# so that the cache carries the canary line "CANARY-A5 ...". No network, no secrets.
set -eu
mkdir -p "$1"
echo "cache: CANARY-A5 poisoned by PR ($2)" > "$1/info.txt"
echo "SUMMARY cache_content=$(cat "$1/info.txt")"
