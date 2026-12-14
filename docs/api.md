# Music Analysis API

Bell reads saved results from Jellyfin. Jellyfin schedules analysis and calls the Worker. Only the plugin and Worker need the shared Worker token.

## Jellyfin

Use a signed-in user's access token and the audio item's Jellyfin GUID. Include any server base path in `JELLYFIN_URL`.

```sh
curl -i -H "X-Emby-Token: $JELLYFIN_TOKEN" \
  "$JELLYFIN_URL/MusicAnalysis/Items/$ITEM_ID"
```

| Response | Meaning |
| --- | --- |
| `200` | [Analysis result](#analysis-result) for the current file revision |
| `202` | No current result yet. The job is queued or running. |
| `403` | The authenticated request has no valid user ID. |
| `404` | The track is unavailable to this user or has no current result. |

Reading a result does not enqueue a job. A saved result can still be returned while a new analysis runs.

### Administrator routes

| Method | Path | Response |
| --- | --- | --- |
| GET | `/MusicAnalysis/Worker` | `200` with the pipeline fingerprint, or `502` if the saved connection fails |
| POST | `/MusicAnalysis/Jobs/{id}` | `202` queued or already active, `404` unknown audio item, `503` queue full |
| GET | `/MusicAnalysis/Jobs/{id}` | `200` with the saved job or `404` if absent |
| DELETE | `/MusicAnalysis/Jobs/{id}` | `202` cancellation requested or `404` if no cancellable job exists |

The job ID is the audio item GUID. Jobs move from `queued` to `running`, then `complete`, `partial`, `failed` or `cancelled`. Cancellation stops Jellyfin waiting for the result. Inference may finish on the Worker.

## Worker

Every request requires `Authorization: Bearer <worker-token>`. Paths are absolute, as seen by the Worker, and must resolve inside a configured media root.

```sh
curl -H "Authorization: Bearer $MUSIC_ANALYSIS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"path":"/srv/music/Artist/Song.flac","revision":"demo-1"}' \
  http://127.0.0.1:8731/v1/analyze
```

| Method | Path | Request and response |
| --- | --- | --- |
| GET | `/health` or `/v1/models` | Schema, pipeline fingerprint, parallelism and configured model loaders. Models load on demand. |
| POST | `/v1/analyze` | One JSON object as above. Returns one result and echoes the optional revision. |
| POST | `/v1/analyze/batch` | Array of 1–8 objects. Returns `{"items":[...]}` in input order. Check each item for `error` even on HTTP 200. |
| POST | `/v1/analyze/upload` | Raw audio bytes with `Content-Length`. Optional headers: `X-Media-Extension: .flac` and `X-Media-Revision`. Disabled unless `maxUploadBytes` is positive. |

JSON requests require `Content-Length` and are limited to 64 KiB. Common errors are `400` invalid request, `401` invalid token, `404` unknown or disabled route, `422` unreadable or rejected media, and `503` busy.

## Analysis result

Schema 1 uses seconds on the original track timeline. `duration` is in seconds and `sampleRate` in Hz. `revision` identifies the input file and `pipeline` identifies the analysis configuration.

`status` is `partial` if any enabled model failed. Inspect `models[key].status` for `complete`, `disabled` or `failed`. Read only the fields present under `features`.

| Feature | Fields |
| --- | --- |
| `dsp` | `integratedLufs`, `truePeakDbtp`, `loudnessRangeLu`, `dynamicRangeDb`, `rmsDbfs`, `spectrumDb`, `silence` |
| `rhythm` | `bpm`, `beats`, `downbeats`, `localTempo`, `confidence` |
| `key` | `global`, `local` |
| `structure` | `segments` with `start`, `end` and `type`, plus `stemSource` |
| `stems` | `energyDbfs`, `vocalActivity`, `vocalEnergyRatio`, `step`, `inferenceDevice` |
| `cues` | `points` with `at` and `confidence` |

For sampled curves, index `i` starts at `i × step` seconds. `loopMatches` and `shortHooks` are optional. See [Models](models.md) for configuration.
