#!/usr/bin/env bash
set -eo pipefail
cd "$(dirname "$0")/.."
server=ai-rule-engine/rule-engine-server
# Use the actual Maven test path including runtime dependencies without loading Spring's datasource.
cp=$(cd "$server" && mvn "$@" -X test-compile | sed -n 's/^.*testPath = \[\(.*\)\]$/\1/p' | tail -1 | sed 's/, /:/g')
test -n "$cp"
javac -proc:none -cp "$cp" -d "$server/target" integration/hcm/Decision.java integration/ClinicalServer.java
exec java -cp "$server/target:$cp" ClinicalServer
