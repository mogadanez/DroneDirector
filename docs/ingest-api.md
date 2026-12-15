# Cutting-data ingest API (DroneDirector → Pack4Back)

DroneDirector users can opt in to share their cutting data: the camera-motion signals of each
clip, the markers the detectors found, the pieces and the user's corrections (allowed markers,
manual pieces, excluded pieces). It is used to tune the detector thresholds and presets.
No video, frames, file names, folder paths or GPS ever leave the computer.

The app sends one upload per footage folder after an export, and when its window closes if the
user exported or corrected something in that folder; in both cases only when the data changed since
the last upload. The server is a small endpoint in the Pack4Back API that validates the
envelope and stores the body in a private S3 bucket.

## Endpoint

```
POST https://pack4back.com/api/dronedirector/v1/uploads
Content-Type: application/json
Content-Encoding: gzip
User-Agent: DroneDirector/<version> (macOS <ver>; arm64)
X-DD-Key: <shared upload key>
```

The URL is not hardcoded in the app: it comes from the build secret `DD_UPLOAD_URL`.

| Response | When |
|---|---|
| `201 {"id": "<upload_id>"}` | stored |
| `200 {"id": "<upload_id>", "duplicate": true}` | the same upload_id was already stored |
| `400 {"error": "..."}` | invalid gzip / JSON / envelope |
| `401` | missing or wrong `X-DD-Key` |
| `413` | body too large |
| `429` | rate limit (the app keeps the upload and retries on the next start) |
| `503` | the server has no upload key configured yet (the app retries later, like 429) |

Retries resend the stored body byte for byte, so `upload_id` and `created` stay the same and a retry
on a later day is still recognised as a duplicate (the date in the S3 key is the UTC day of `created`).

Limits: gzip body ≤ 8 MB, decompressed ≤ 32 MB, ≤ 500 clips.

```
POST https://pack4back.com/api/dronedirector/v1/forget
Content-Type: application/json
X-DD-Key: <shared upload key>

{"install_id": "<uuid>"}          → 202: every object of this install is deleted
```

The install id is shown in the app (start screen → data sharing → "Your install id"), so a user
can ask for deletion.

## Body (schema 1)

```json
{
  "schema": 1,
  "upload_id": "7d0b1f9e-…",          // uuid4, new for every upload
  "install_id": "c2a4…",              // uuid4, random per installation
  "folder_id": "91e3…",               // uuid4, random per footage folder (stored in its plan)
  "created": "2026-12-15T17:04:11Z",
  "trigger": "export",                // export | close | manual
  "app": {"version": "0.1.0", "analysis": 2, "os": "macOS 27.2", "arch": "arm64"},  // analysis: motion-analysis version of "signals"
  "params": {"min_len": 8, "max_len": 58, "jerk": 0.02, "…": "…"},
  "preset": "balanced",               // strict | balanced | lenient | null (custom params)
  "export": {"codec": "h264", "encoder": "auto", "bitrate": "source"},
  "clips": [
    {
      "idx": 0,                       // order in the folder; no file names
      "fps": 29.97, "duration": 81.2,
      "video": {"width": 3840, "height": 2160, "codec": "hevc", "transfer": "arib-std-b67",
                "model": "DJI Air 3S"},
      "edits": {
        "allow":    [{"type": "speed", "start": 14.6, "end": 20.4}],
        "pinned":   [{"start": 3.7, "end": 16.9}],
        "excluded": [{"start": 24.0, "end": 31.1}],
        "preset":   "lenient"           // this clip's own preset, null = the folder's params
      },
      "markers": [{"type": "jerk", "start": 11.7, "end": 15.6, "allowed": false,
                   "value": 2.47, "…": "…"}],
      "pieces": [{"start": 3.7, "end": 16.9, "kind": "pinned", "status": "ok",
                  "enabled": true, "exported": true}],
      "signals": {                    // per-frame camera motion, see dronedirector/analyze.py
        "n": 2434, "dtype": "float32-le", "encoding": "base64",
        "dx": "…", "dy": "…", "rot": "…", "logs": "…", "inl": "…"
      }
    }
  ]
}
```

The server validates only the envelope (`schema`, the three uuids, `created`, `app.version`,
`trigger`, `clips` is an array within limits) and stores the body as is; the clip contents are
for offline analysis.

## Storage

Private bucket, objects:

```
dronedirector/v1/<install_id>/<folder_id>/<YYYY-MM-DD>_<upload_id>.json.gz
```

The newest object per `folder_id` is the user's final decision for that folder; older ones show
how they got there.

---

## Server task for Pack4Back (brief for the implementing agent)

Repository: `mogadanez/pack4back` (local checkout `~/projects/iExped/pack4back`). Follow its
`CLAUDE.md` / `AGENTS.md`: new logic in `apps/api/src/`, English only, update `AGENT_TASK.md`
and `ARCHITECTURE.md`, `npm run typecheck && npm run build` and the api tests before finishing.

1. **Nest module `apps/api/src/dronedirector/`**
   - `POST /api/dronedirector/v1/uploads` and `POST /api/dronedirector/v1/forget` exactly as
     specified above (public, no user auth; check `X-DD-Key` against config
     `DRONEDIRECTOR_UPLOAD_KEY` with a constant-time compare).
   - Read the raw body (do not let a global JSON parser touch it): enforce the 8 MB limit while
     reading, gunzip with a 32 MB output cap, parse, validate the envelope (zod or
     class-validator, whichever the api already uses), store the original gzip bytes
     (`ContentType: application/json`, `ContentEncoding: gzip`, metadata `app-version`,
     `schema`). Accept an uncompressed JSON body too and gzip it before storing.
   - Idempotency: `HeadObject` on the key first; if present → `200 {"id", "duplicate": true}`.
   - `forget`: list and delete everything under `dronedirector/v1/<install_id>/`.
   - Rate limits with the existing `@nestjs/throttler`: 20 uploads per hour per client IP,
     200 per day per `install_id` (Redis storage if the api already has one).
   - Never log the body; do not store IPs. Log one line per upload: install/folder/upload ids,
     size, clip count.
   - Tests: envelope validation, size limits, bad key, duplicate, forget (S3 mocked).
2. **Public routing.** Make the path reachable from the internet at
   `https://pack4back.com/api/dronedirector/v1/*` (through whatever proxies the public api
   today: React Router BFF / Express in `server.mjs`, ALB rules, CloudFront behaviours). It must
   allow `POST` with bodies up to 8 MB, must not be cached, and must forward `X-DD-Key` and
   `Content-Encoding`. Prefer the same mechanism other public api routes (e.g. `/mcp`) use.
3. **Terraform (`pack4back-infrastructure/`)**
   - New bucket `pack4back4-dronedirector-data`: block all public access, SSE-S3 (AES256),
     ownership enforced, lifecycle: transition to STANDARD_IA after 30 days, abort incomplete
     multipart uploads after 1 day. No versioning.
   - ECS task role of the api: `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject` on
     `arn:aws:s3:::pack4back4-dronedirector-data/dronedirector/*`, `s3:ListBucket` on the bucket
     with a `dronedirector/*` prefix condition.
   - SSM parameter `/ecs/DRONEDIRECTOR_UPLOAD_KEY` (SecureString, value set by hand, Terraform
     ignores value changes) passed to the api container as a secret, and
     `DRONEDIRECTOR_BUCKET=pack4back4-dronedirector-data` as an env var — the same way existing
     `/ecs/*` parameters are wired (`infra-ssm.tf`, `ecs.tf`).
   - Any CloudFront/ALB changes from step 2.
   - **Do not run `terraform apply`** and do not touch the state files (`terraform.tfstate`,
     `errored.tfstate`). Run `terraform fmt`, `terraform validate` and `terraform plan`, and hand
     the plan summary to the user, who applies it.
4. **Hand-off to the user**
   - The command to set the key (they generate it, e.g. `openssl rand -hex 32`):
     `aws ssm put-parameter --name /ecs/DRONEDIRECTOR_UPLOAD_KEY --type SecureString --overwrite --value <key>`;
     the same value goes to the DroneDirector GitHub secret `DD_UPLOAD_KEY`, and
     `DD_UPLOAD_URL=https://pack4back.com/api/dronedirector/v1/uploads`.
   - A curl smoke test against production after deploy:
     `echo '{"schema":1,…}' | gzip | curl -sS -X POST --data-binary @- -H 'Content-Encoding: gzip' -H 'Content-Type: application/json' -H "X-DD-Key: $KEY" https://pack4back.com/api/dronedirector/v1/uploads`
     → 201, and the object is in the bucket.
