#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "usage: $0 <built ZCode source directory> <new output directory>" >&2
    exit 2
fi

tui_package="$(realpath "$1")/apps/zcode-cli/packages/tui"
output="$(realpath -m "$2")"
node_path="$(node -p 'process.execPath')"
node -e 'if (process.platform !== "linux" || process.arch !== "x64" || !process.report.getReport().header.glibcVersionRuntime || !process.versions.node.startsWith("24.")) process.exit(1)' || {
    echo 'TUI runtime preparation requires glibc Node.js 24 on Linux x86_64' >&2
    exit 1
}
test -s "$tui_package/dist/index.js"
mkdir "$output"
node --input-type=module - "$tui_package/package.json" "$output/package.json" <<'JS'
import fs from "node:fs";
const [, , source, destination] = process.argv;
const { dependencies } = JSON.parse(fs.readFileSync(source, "utf8"));
// The TUI bundle already includes its @zcode workspace dependencies.
const runtimeDependencies = Object.fromEntries(
  Object.entries(dependencies).filter(([name]) => !name.startsWith("@zcode/")),
);
fs.writeFileSync(destination, JSON.stringify({ private: true, dependencies: runtimeDependencies }));
JS
pnpm --dir "$output" install --prod --ignore-scripts --config.node-linker=hoisted
install -Dm0644 "$tui_package/package.json" "$output/node_modules/@zcode/tui/package.json"
install -Dm0644 "$tui_package/dist/index.js" "$output/node_modules/@zcode/tui/dist/index.js"

# Node and OpenTUI must use the same glibc. Keep their libraries private to this executable.
mkdir "$output/lib"
ldd "$node_path" | while read -r name arrow target _; do
    if [[ "$arrow" == '=>' ]]; then
        [[ "$target" == /* ]] || { echo "error: unresolved Node dependency $name" >&2; exit 1; }
        install -m0644 "$target" "$output/lib/$name"
    fi
done
install -m0755 "$(patchelf --print-interpreter "$node_path")" "$output/lib/ld-linux-x86-64.so.2"
install -m0755 "$node_path" "$output/node"
patchelf --set-interpreter /opt/zcode/tui-runtime/lib/ld-linux-x86-64.so.2 \
    --force-rpath --set-rpath '$ORIGIN/lib' "$output/node"
"$output/lib/ld-linux-x86-64.so.2" --library-path "$output/lib" "$output/node" --version
