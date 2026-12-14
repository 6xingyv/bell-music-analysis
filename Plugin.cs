using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.MusicAnalysis;

public sealed class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    public static Plugin Current { get; private set; } = null!;
    public Plugin(IApplicationPaths paths, IXmlSerializer serializer) : base(paths, serializer) =>
        Current = this;

    public override Guid Id => new("aec34423-3d88-4546-b1da-2cb68fa3f212");
    public override string Name => "Music Analysis";
    public override string Description => "Track rhythm, key, structure, stems, loudness and cue points.";

    public IEnumerable<PluginPageInfo> GetPages()
    {
        yield return new PluginPageInfo
        {
            Name = "MusicAnalysis",
            EmbeddedResourcePath = "Jellyfin.Plugin.MusicAnalysis.Configuration.html"
        };
    }
}

public sealed class PluginConfiguration : BasePluginConfiguration
{
    public string WorkerUrl { get; set; } = "http://127.0.0.1:8731/";
    public string ServerMediaPrefix { get; set; } = "";
    public string WorkerMediaPrefix { get; set; } = "";
    public bool UploadMedia { get; set; }
    public bool ScanOnStartup { get; set; }
    public int MaxTracksPerScan { get; set; }
    public int ConcurrentTracks { get; set; } = 1;
    public int RequestTimeoutMinutes { get; set; } = 30;
    public bool Enabled { get; set; } = true;
}

public sealed class ServiceRegistrator : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost host)
    {
        services.AddSingleton<AnalysisStore>();
        services.AddHttpClient<AnalysisClient>(client => client.Timeout = Timeout.InfiniteTimeSpan)
            .ConfigurePrimaryHttpMessageHandler(() => new HttpClientHandler { AllowAutoRedirect = false });
        services.AddSingleton<AnalysisJobs>();
        services.AddHostedService(provider => provider.GetRequiredService<AnalysisJobs>());
    }
}
