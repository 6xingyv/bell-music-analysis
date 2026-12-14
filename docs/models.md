# Models

[Worker setup](worker.md) installs all five models. The [CPU preset](../worker/config.models.json) enables them together. DSP runs on every track, even with `"models": {}`.

| Model | Config key | Weights | Output |
| --- | --- | --- | --- |
| Beat This! | `rhythm` | `models/beat-this-final0.ckpt` | BPM, beats, downbeats, local tempo and confidence |
| S-Key | `key` | `models/skey.pt` | Global key and local key changes |
| All-In-One | `structure` | `harmonix-all` in the model cache | Labeled sections with start and end times |
| MSS | `stems` | `models/separator.tflite` | Vocal activity and energy for vocals, drums, bass and other |
| CUE-DETR | `cues` | `models/cue-detr/` | Candidate transition times and confidence |

## Choose models

Copy `config.models.json` to `config.json` in the `worker` directory. Remove any entries you do not need. Paths resolve relative to the config file.

For example, to analyze tempo and key alongside DSP:

```json
{
  "models": {
    "rhythm": { "checkpoint": "models/beat-this-final0.ckpt" },
    "key": { "checkpoint": "models/skey.pt", "windowSeconds": 24 }
  }
}
```

Run one track from the activated Worker environment:

```sh
python -m analysis_worker --config config.json --media-root /srv/music --analyze "/srv/music/Artist/Song.flac"
```

Check `models` in the [result](api.md#analysis-result). To use the same settings for Jellyfin, restart the Worker with `--config config.json`.

## Configure inference

- **GPU** — Set `device` to `cuda:0` on PyTorch models with a CUDA-enabled PyTorch installation. MSS uses LiteRT and accepts `cpu`, `gpu` or `auto`. Only `auto` falls back to CPU if GPU initialization fails.
- **Structure** — The preset uses `backend: "portable"` and `reuseMss: true` to share separated audio. If you remove `stems`, also remove `reuseMss` or set it to `false`.
- **S-Key** — An ONNX export requires ONNX Runtime. Match `input`, `output`, `provider` and `labels` to the export. The bundled preset uses PyTorch.
- **CUE-DETR** — `threshold` defaults to 0.9 and `minimumGapSeconds` to 2. Bell chooses the final transition.
- **Concurrency** — Start with `--parallelism 2` and set **Concurrent tracks** to 2 in Jellyfin. Restart Jellyfin after changing it. For concurrent separation set `stems.instances` to 2. Each instance uses its own model memory.
