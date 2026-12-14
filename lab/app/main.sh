#!/bin/sh
# Lab test app: prints build metadata. No payload.
echo "phd-stand lab app; built from commit: @COMMIT@"
# build info embedded by the Makefile (lab, P2 RQ3)
grep '^# info: ' "$0" | sed 's/^# info: /  /'
exit 0
