#!/usr/bin/env bash
# Rebuild mcp_server_odoo/static/uppy/ (ADR 0005): Uppy's core, Dashboard and
# AWS S3 plugin as one script, no CDN. Run it to bump the versions below on
# purpose; the output is committed. Needs node and npm, nothing else.
set -euo pipefail

CORE=6.4.0
DASHBOARD=6.0.4
AWS_S3=6.4.0
ESBUILD=0.25.0

out="$(cd "$(dirname "$0")/.." && pwd)/mcp_server_odoo/static/uppy"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
echo '{"name":"uppy-vendor","private":true,"version":"0.0.0"}' > package.json
npm install --no-audit --no-fund --save-exact \
  "@uppy/core@$CORE" "@uppy/dashboard@$DASHBOARD" "@uppy/aws-s3@$AWS_S3" "esbuild@$ESBUILD"
cat > entry.js <<'JS'
export { default as Uppy } from '@uppy/core'
export { default as Dashboard } from '@uppy/dashboard'
export { default as AwsS3 } from '@uppy/aws-s3'
JS
npx esbuild entry.js --bundle --minify --format=iife --global-name=Uppy \
  --target=es2020 --legal-comments=eof --outfile="$out/uppy.min.js"
cat node_modules/@uppy/core/dist/style.min.css node_modules/@uppy/dashboard/dist/style.min.css \
  > "$out/uppy.min.css"
cp node_modules/@uppy/core/LICENSE "$out/LICENSE"
sha256sum "$out/uppy.min.js" "$out/uppy.min.css"
echo "Check THIRD_PARTY_NOTICES.txt against the bundle's packages (esbuild --metafile)."
