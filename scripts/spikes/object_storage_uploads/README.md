# Spike: uploads straight into object storage

Answers one question for [ADR 0005](../../../docs/adr/0005-large-uploads-through-object-storage.md):
does a real bucket do what the design leans on? Presigned PUT from a plain
client, presigned multipart parts, the result byte for byte, a ranged GET, an
expired link refused, CORS for our origin, a lifecycle rule. It exits non-zero
on the first claim that fails. Imported by nothing.

```bash
pip install boto3 httpx
S3_ENDPOINT=https://fsn1.your-objectstorage.com S3_REGION=fsn1 \
S3_BUCKET=<bucket> S3_ACCESS_KEY=<key> S3_SECRET_KEY=<secret> \
python scripts/spikes/object_storage_uploads/spike.py
```

Use a bucket made for uploads: the script sets its CORS rule and lifecycle
rule. It writes only under `spike/<random>/` and removes what it wrote.

Measured:

- 2026-12-21, moto 5 (local): every claim passes except the expired link,
  because moto checks no signatures. Proves the script, not a provider.
- Hetzner Object Storage: not yet run.
