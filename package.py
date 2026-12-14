"""Package only redistributable plugin and Worker files after a Release build."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root = Path(__file__).resolve().parent
out = root / "dist"
out.mkdir(exist_ok=True)
dll = root / "bin/Release/net10.0/Jellyfin.Plugin.MusicAnalysis.dll"
if not dll.is_file():
    raise SystemExit("Run dotnet build -c Release first")
with ZipFile(out / "MusicAnalysis.zip", "w", ZIP_DEFLATED) as archive:
    archive.write(dll, dll.name)
model = root / "worker/models/separator.tflite"
if sha256(model.read_bytes()).hexdigest() != "5c26862181c29cc24d0f39c247910195eaf1fa685451b88748c497dba7b664e5":
    raise SystemExit("Run git lfs pull before packaging")
with ZipFile(out / "AnalysisWorker.zip", "w", ZIP_DEFLATED) as archive:
    archive.write(model, "worker/models/separator.tflite")
    for name in ("worker/config.models.json", "worker/download_models.py",
                 "worker/requirements-models.txt", "worker/preprocessor_config.json", "README.md", "docs/worker.md", "docs/models.md", "docs/api.md", "docs/img/icon.png", "worker/Dockerfile",
                 "worker/.dockerignore", "worker/config.example.json", "worker/requirements.txt"):
        archive.write(root / name, name)
    for source in sorted((root / "worker/analysis_worker").glob("*.py")):
        archive.write(source, source.relative_to(root))
