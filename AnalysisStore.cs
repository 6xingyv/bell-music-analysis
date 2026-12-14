using System.Text.Json;
using MediaBrowser.Common.Configuration;

namespace Jellyfin.Plugin.MusicAnalysis;

public sealed record Job(Guid ItemId, string Status, string? Revision, string? Pipeline,
    DateTimeOffset Updated, string? Error = null);

public sealed class AnalysisStore
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly string _jobs;
    private readonly string _results;

    public AnalysisStore(IApplicationPaths paths)
    {
        var root = Path.Combine(paths.DataPath, "music-analysis");
        _jobs = Directory.CreateDirectory(Path.Combine(root, "jobs")).FullName;
        _results = Directory.CreateDirectory(Path.Combine(root, "results")).FullName;
    }

    public Job? GetJob(Guid id) => Read<Job>(PathFor(_jobs, id));
    public JsonElement? GetResult(Guid id)
    {
        var result = Read<JsonElement>(PathFor(_results, id));
        return result.ValueKind == JsonValueKind.Undefined ? null : result;
    }

    public IEnumerable<Job> Unfinished()
    {
        foreach (var path in Directory.EnumerateFiles(_jobs, "*.json"))
        {
            if (Read<Job>(path) is { Status: "queued" or "running" } job)
                yield return job;
        }
    }

    public void Save(Job job) => Write(PathFor(_jobs, job.ItemId), job);
    public void SaveResult(Guid id, JsonElement result) => Write(PathFor(_results, id), result);

    private static string PathFor(string folder, Guid id) => Path.Combine(folder, id.ToString("N") + ".json");
    private static T? Read<T>(string path)
    {
        try
        {
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
            return JsonSerializer.Deserialize<T>(stream, Json);
        }
        catch (FileNotFoundException) { return default; }
        catch (JsonException) { return default; }
    }

    private static void Write<T>(string path, T value)
    {
        var temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var stream = new FileStream(temp, FileMode.CreateNew))
            {
                JsonSerializer.Serialize(stream, value, Json);
                stream.Flush(flushToDisk: true);
            }
            File.Move(temp, path, overwrite: true);
        }
        finally
        {
            File.Delete(temp);
        }
    }
}
