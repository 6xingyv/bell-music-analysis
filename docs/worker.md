# Worker setup

Run the Worker on the Jellyfin host with read access to your music. These examples use Python 3.12, Git and [FFmpeg](https://ffmpeg.org/download.html).

## 1. Get the Worker

Extract `AnalysisWorker.zip` and open a terminal in the extracted folder. The ZIP includes the MSS model.

<details>
<summary>Using a Git checkout instead?</summary>

From the repository root, download the MSS model with [Git LFS](https://git-lfs.com/).

```sh
git lfs install
git lfs pull --include="worker/models/separator.tflite"
```

</details>

## 2. Install and download models

```sh
cd worker
python -m venv .venv
```

Activate the environment with `source .venv/bin/activate` on Linux or macOS, or `.\.venv\Scripts\Activate.ps1` in PowerShell.

```sh
python -m pip install -r requirements-models.txt
python download_models.py
```

This prepares Beat This!, S-Key, All-In-One and CUE-DETR. Start the Worker as the same user so it can read the model cache.

## 3. Start the Worker

Generate a token **once**. Copy the resulting `worker-token` file to `music-analysis/worker-token` inside Jellyfin’s **data directory**. Create the folder if needed and give the Jellyfin service read access.

```sh
python -c "import secrets; open('worker-token', 'x').write(secrets.token_hex(32))"
```

Replace `/srv/music` with your music folder. Run this command again after a restart with the environment activated.

```sh
python -m analysis_worker --config config.models.json --media-root "/srv/music" --token-file worker-token
```

## 4. Connect Jellyfin

Open **Dashboard → Plugins → Music Analysis**. Use `http://127.0.0.1:8731` if both processes share a network namespace. Otherwise enter the Worker address reachable from Jellyfin and start the Worker with `--host 0.0.0.0` on a private network.

Keep **Send audio over HTTP** off. Compare the path of one song on both sides.

- Same path? Leave both prefixes **empty**, including in Docker.
- Different paths? Replace only the part before the shared folder structure.

| | Path to the same song | Prefix to enter |
| --- | --- | --- |
| Jellyfin | `/music/Artist/Song.flac` | `/music` |
| Worker | `/srv/music/Artist/Song.flac` | `/srv/music` |

The Worker must be able to read the file under `--media-root`. Save and select **Check saved connection**, then run **Dashboard → Scheduled Tasks → Analyze music library**.

[Models](models.md) · [API](api.md)
