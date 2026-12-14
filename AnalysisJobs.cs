using System.Text.Json;
using System.Threading.Channels;
using Jellyfin.Data.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Audio;
using MediaBrowser.Controller.Library;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Tasks;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.MusicAnalysis;

public sealed class AnalysisJobs(ILibraryManager library, AnalysisClient worker, AnalysisStore store, ILogger<AnalysisJobs> logger)
    : BackgroundService
{
    private readonly object _gate = new();
    private readonly Dictionary<Guid, CancellationTokenSource> _active = [];
    private readonly Channel<Guid> _manual = Channel.CreateBounded<Guid>(256);
    private static int ConcurrentTracks => Math.Clamp(Plugin.Current.Configuration.ConcurrentTracks, 1, 4);
    private readonly Lazy<SemaphoreSlim> _analysisSlots = new(() => new SemaphoreSlim(ConcurrentTracks));

    public bool Enqueue(Guid id)
    {
        lock (_gate)
        {
            if (_active.ContainsKey(id) || store.GetJob(id)?.Status == "queued")
                return true;
            if (!_manual.Writer.TryWrite(id))
                return false;
            store.Save(new Job(id, "queued", null, null, DateTimeOffset.UtcNow));
            return true;
        }
    }

    public bool Cancel(Guid id)
    {
        lock (_gate)
        {
            if (_active.TryGetValue(id, out var active))
            {
                active.Cancel();
                return true;
            }
            var job = store.GetJob(id);
            if (job?.Status != "queued") return false;
            store.Save(job with { Status = "cancelled", Updated = DateTimeOffset.UtcNow });
            return true;
        }
    }

    protected override async Task ExecuteAsync(CancellationToken ct)
    {
        var options = new ParallelOptions
        {
            MaxDegreeOfParallelism = ConcurrentTracks,
            CancellationToken = ct
        };
        await Parallel.ForEachAsync(store.Unfinished(), options,
            async (job, token) => await RunManual(job.ItemId, token, recover: true));
        await Parallel.ForEachAsync(_manual.Reader.ReadAllAsync(ct), options,
            async (id, token) => await RunManual(id, token));
    }

    private async Task RunManual(Guid id, CancellationToken ct, bool recover = false)
    {
        try
        {
            var config = Plugin.Current.Configuration;
            var item = library.GetItemById<Audio>(id);
            if (!config.Enabled || item?.Path is null)
            {
                store.Save(new Job(id, "failed", null, null, DateTimeOffset.UtcNow, "Item or Worker unavailable."));
                return;
            }
            var pipeline = await worker.Pipeline(config, ct);
            await Analyze(item, pipeline, config, ct, force: true, recover: recover);
        }
        catch (Exception error) when (!ct.IsCancellationRequested)
        {
            store.Save(new Job(id, "failed", null, null, DateTimeOffset.UtcNow, error.GetType().Name));
            logger.LogWarning(error, "Unable to start manual analysis for {ItemId}", id);
        }
    }

    public async Task Scan(IProgress<double> progress, CancellationToken ct)
    {
        var config = Plugin.Current.Configuration;
        if (!config.Enabled) return;
        var pipeline = await worker.Pipeline(config, ct);
        var query = new InternalItemsQuery
        {
            IncludeItemTypes = [BaseItemKind.Audio],
            IsVirtualItem = false
        };
        var tracks = library.GetItemList(query).OfType<Audio>().Where(item => item.Path is not null).ToArray();
        var progressGate = new object();
        var scanned = 0;
        var attempted = 0;
        bool Admit()
        {
            // Called under the job lock, after cached and duplicate items are excluded.
            if (config.MaxTracksPerScan > 0 && attempted >= config.MaxTracksPerScan) return false;
            attempted++;
            return true;
        }

        await Parallel.ForEachAsync(
            tracks,
            new ParallelOptions { MaxDegreeOfParallelism = ConcurrentTracks, CancellationToken = ct },
            async (track, token) =>
            {
                if (config.MaxTracksPerScan <= 0 || Volatile.Read(ref attempted) < config.MaxTracksPerScan)
                    await Analyze(track, pipeline, config, token, admit: Admit);
                lock (progressGate)
                    progress.Report(++scanned * 100.0 / tracks.Length);
            });
        progress.Report(100);
    }

    public static string? Revision(Audio item)
    {
        if (string.IsNullOrWhiteSpace(item.Path) || !Path.IsPathFullyQualified(item.Path))
            return null;
        var file = new FileInfo(item.Path);
        return file.Exists ? $"{file.Length:x}-{file.LastWriteTimeUtc.Ticks:x}" : null;
    }

    private async Task Analyze(Audio item, string pipeline, PluginConfiguration config, CancellationToken ct,
        bool force = false, bool recover = false, Func<bool>? admit = null)
    {
        var slots = _analysisSlots.Value;
        await slots.WaitAsync(ct);
        try
        {
            await AnalyzeTrack(item, pipeline, config, ct, force, recover, admit);
        }
        finally
        {
            slots.Release();
        }
    }

    private async Task AnalyzeTrack(Audio item, string pipeline, PluginConfiguration config, CancellationToken ct,
        bool force, bool recover, Func<bool>? admit)
    {
        var id = item.Id;
        var revision = Revision(item);
        if (revision is null)
        {
            if (force) store.Save(new Job(id, "failed", null, pipeline, DateTimeOffset.UtcNow, "No local audio file."));
            return;
        }
        using var cancellation = CancellationTokenSource.CreateLinkedTokenSource(ct);
        lock (_gate)
        {
            var previous = store.GetJob(id);
            if (_active.ContainsKey(id)) return;
            if (force && !recover && previous?.Status != "queued") return;
            if (!force && previous?.Status == "queued") return;
            var same = previous is not null && previous.Revision == revision && previous.Pipeline == pipeline;
            if (!force && same && previous is not null)
            {
                if (previous.Status is "complete") return;
                if (previous.Status is "partial" or "failed" or "cancelled" &&
                    DateTimeOffset.UtcNow - previous.Updated < TimeSpan.FromHours(6))
                    return;
            }
            if (admit is not null && !admit()) return;
            store.Save(new Job(id, "running", revision, pipeline, DateTimeOffset.UtcNow));
            _active.Add(id, cancellation);
        }
        try
        {
            JsonElement result = await worker.Analyze(item.Path, revision, pipeline, config, cancellation.Token);
            lock (_gate)
            {
                cancellation.Token.ThrowIfCancellationRequested();
                if (Revision(item) != revision)
                    throw new IOException("Media changed while the Worker was analyzing it.");
                store.SaveResult(id, result);
                var status = result.GetProperty("status").GetString() == "complete" ? "complete" : "partial";
                store.Save(new Job(id, status, revision, pipeline, DateTimeOffset.UtcNow));
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested)
        {
            store.Save(new Job(id, ct.IsCancellationRequested && force ? "queued" : "cancelled",
                revision, pipeline, DateTimeOffset.UtcNow));
        }
        catch (Exception error)
        {
            store.Save(new Job(id, "failed", revision, pipeline, DateTimeOffset.UtcNow, error.GetType().Name));
            logger.LogWarning(error, "Music analysis failed for {ItemId}", id);
        }
        finally
        {
            lock (_gate) _active.Remove(id);
        }
    }
}

public sealed class MusicAnalysisTask(AnalysisJobs jobs) : IScheduledTask
{
    public string Name => "Analyze music library";
    public string Key => "MusicAnalysis.Scan";
    public string Description => "Analyze new and updated local audio with the configured Analysis Worker.";
    public string Category => "Music Analysis";

    public Task ExecuteAsync(IProgress<double> progress, CancellationToken cancellationToken) =>
        jobs.Scan(progress, cancellationToken);

    public IEnumerable<TaskTriggerInfo> GetDefaultTriggers()
    {
        if (Plugin.Current.Configuration.ScanOnStartup)
            yield return new TaskTriggerInfo { Type = TaskTriggerInfoType.StartupTrigger };
        yield return new TaskTriggerInfo { Type = TaskTriggerInfoType.IntervalTrigger, IntervalTicks = TimeSpan.FromHours(6).Ticks };
    }
}
