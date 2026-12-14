<h1>
    <img src="./docs/img/icon.png" width="100" alt="App Icon" align="right"/>
    Bell Music Analysis
</h1>

<a href="https://github.com/6xingyv/bell-music-analysis/stargazers">
    <img src="https://img.shields.io/github/stars/6xingyv/bell-music-analysis?style=social" alt="Stars">
</a>
<a href="https://github.com/6xingyv/bell-music-analysis/releases/latest">
    <img src="https://img.shields.io/badge/Releases-Github-white.svg" alt="Github Releases">
</a>
<a href="https://t.me/mocha_pot">
    <img src="https://img.shields.io/badge/Telegram-Community-blue?logo=telegram" alt="Telegram">
</a>

The music analysis plugin used in [Bell](https://github.com/6xingyv/bell).

## 🎧 Installation

1. Add this repository under **Dashboard → Plugins → Repositories**.

   https://raw.githubusercontent.com/6xingyv/bell-music-analysis/manifest/manifest.json

2. Install **Music Analysis** from the catalog and restart Jellyfin.
3. Download [AnalysisWorker.zip](https://github.com/6xingyv/bell-music-analysis/releases/latest/download/AnalysisWorker.zip) and follow the [Worker setup](docs/worker.md).

Requires Jellyfin 12.0 or later.

[Models](docs/models.md) · [API](docs/api.md)

## 🛠 Build

Use .NET 10 and run `dotnet build -c Release`, then `python package.py`. For a custom Jellyfin build, add `-p:JellyfinServerRoot=/path/to/server`.
