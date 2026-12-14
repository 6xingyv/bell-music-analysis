using System.Net.Http.Headers;
using System.Text.Json;
using MediaBrowser.Common.Configuration;

namespace Jellyfin.Plugin.MusicAnalysis;

public sealed class AnalysisClient(HttpClient http, IApplicationPaths paths)
{
    public async Task<string> Pipeline(PluginConfiguration config, CancellationToken cancellationToken)
    {
        var json = await Send(HttpMethod.Get, "/v1/models", null, config, cancellationToken);
        if (json.GetProperty("schemaVersion").GetInt32() != 1)
            throw new InvalidDataException("Unsupported Worker schema.");
        return json.GetProperty("pipeline").GetString() ?? throw new InvalidDataException("Missing Worker identity.");
    }

    public async Task<JsonElement> Analyze(string path, string revision, string pipeline, PluginConfiguration config, CancellationToken cancellationToken)
    {
        JsonElement json;
        if (config.UploadMedia)
        {
            await using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
                bufferSize: 65536, useAsync: true);
            using var content = new StreamContent(file);
            content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
            content.Headers.ContentLength = file.Length;
            content.Headers.Add("X-Media-Extension", Path.GetExtension(path));
            content.Headers.Add("X-Media-Revision", revision);
            json = await Send(HttpMethod.Post, "/v1/analyze/upload", content, config, cancellationToken);
        }
        else
        {
            json = await Send(HttpMethod.Post, "/v1/analyze", new { path = MapPath(path, config), revision }, config, cancellationToken);
        }
        if (json.GetProperty("schemaVersion").GetInt32() != 1 ||
            json.GetProperty("revision").GetString() != revision ||
            json.GetProperty("pipeline").GetString() != pipeline ||
            json.GetProperty("timeUnit").GetString() != "seconds")
        {
            throw new InvalidDataException("Worker returned a result for a different pipeline or media revision.");
        }
        return json;
    }

    private async Task<JsonElement> Send(HttpMethod method, string route, object? body, PluginConfiguration config, CancellationToken cancellationToken)
    {
        var token = Environment.GetEnvironmentVariable("MUSIC_ANALYSIS_TOKEN");
        if (string.IsNullOrWhiteSpace(token))
        {
            var tokenFile = Path.Combine(paths.DataPath, "music-analysis", "worker-token");
            if (File.Exists(tokenFile))
                token = (await File.ReadAllTextAsync(tokenFile, cancellationToken)).Trim();
        }
        if (string.IsNullOrWhiteSpace(token))
            throw new InvalidOperationException("Set MUSIC_ANALYSIS_TOKEN or provide the worker-token file in Jellyfin's data directory.");
        var endpoint = new Uri(config.WorkerUrl, UriKind.Absolute);
        if (endpoint.Scheme is not ("http" or "https") || endpoint.UserInfo.Length != 0 ||
            endpoint.Query.Length != 0 || endpoint.Fragment.Length != 0)
            throw new InvalidOperationException("Worker URL must be HTTP or HTTPS.");
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(TimeSpan.FromMinutes(Math.Clamp(config.RequestTimeoutMinutes, 1, 120)));
        using var request = new HttpRequestMessage(method, new Uri(endpoint.AbsoluteUri.TrimEnd('/') + route));
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        if (body is HttpContent streamContent)
        {
            request.Content = streamContent;
        }
        else if (body is not null)
        {
            // Send a known length for the Worker's bounded JSON reader.
            request.Content = new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(body, JsonSerializerOptions.Web));
            request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        }
        using var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        response.EnsureSuccessStatusCode();
        await using var stream = await response.Content.ReadAsStreamAsync(timeout.Token);
        using var json = await JsonDocument.ParseAsync(stream, cancellationToken: timeout.Token);
        return json.RootElement.Clone();
    }

    internal static string MapPath(string path, PluginConfiguration config)
    {
        if (string.IsNullOrWhiteSpace(config.ServerMediaPrefix))
        {
            if (!string.IsNullOrWhiteSpace(config.WorkerMediaPrefix))
                throw new InvalidOperationException("Set both media prefixes or leave both empty.");
            return path;
        }
        if (!Path.IsPathFullyQualified(config.ServerMediaPrefix))
            throw new InvalidOperationException("The Jellyfin media prefix must be absolute.");
        var relative = Path.GetRelativePath(config.ServerMediaPrefix, path);
        if (Path.IsPathRooted(relative) || relative == ".." || relative.StartsWith(".." + Path.DirectorySeparatorChar))
            throw new InvalidOperationException("The item is outside the configured Jellyfin media prefix.");
        var prefix = config.WorkerMediaPrefix;
        if (string.IsNullOrWhiteSpace(prefix))
            throw new InvalidOperationException("Set a Worker media prefix for the path mapping.");
        var separator = prefix.Contains('\\') ? '\\' : '/';
        return prefix.TrimEnd('/', '\\') + separator + relative.Replace(Path.DirectorySeparatorChar, separator);
    }
}
