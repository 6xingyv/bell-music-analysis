"""Prepare the CPU model preset without changing user configuration."""
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from urllib.request import urlretrieve

root = Path(__file__).resolve().parent / "models"
separator = root / "separator.tflite"
if not separator.is_file() or sha256(separator.read_bytes()).hexdigest() != "5c26862181c29cc24d0f39c247910195eaf1fa685451b88748c497dba7b664e5":
    raise SystemExit("Missing MSS weights. Run git lfs pull or extract the full Worker ZIP.")

from beat_this.inference import CHECKPOINT_URL
from skey.key_detection import DEFAULT_CHECKPOINT_PATH
from huggingface_hub import hf_hub_download
from allin1_infer import AllInOneSession

beat = root / "beat-this-final0.ckpt"
digest = "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331"
if not beat.exists() or sha256(beat.read_bytes()).hexdigest() != digest:
    tmp = beat.with_suffix(".part")
    urlretrieve(f"{CHECKPOINT_URL}/final0.ckpt", tmp)
    if sha256(tmp.read_bytes()).hexdigest() != digest:
        raise SystemExit("Unexpected Beat This! checksum")
    tmp.replace(beat)
copyfile(DEFAULT_CHECKPOINT_PATH, root / "skey.pt")
cue = root / "cue-detr"
cue.mkdir(exist_ok=True)
for name in ("config.json", "model.safetensors"):
    hf_hub_download("disco-eth/cue-detr", name, local_dir=cue,
                    revision="caca89ab48f3187a98beb0fdf782e7f0626dcad2")
copyfile(root.parent / "preprocessor_config.json", cue / "preprocessor_config.json")
AllInOneSession(model="harmonix-all", device="cpu").load()
print("Models ready. Start the Worker with --config config.models.json --media-root /path/to/music")
