using System.Text.Json;
using MediaBrowser.Controller.Entities.Audio;
using MediaBrowser.Controller.Library;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.MusicAnalysis;

[ApiController]
[Authorize]
[Route("MusicAnalysis")]
public sealed class AnalysisController(ILibraryManager library, AnalysisStore store, AnalysisJobs jobs) : ControllerBase
{
    [HttpGet("Worker")]
    [Authorize(Policy = "RequiresElevation")]
    public async Task<IActionResult> Worker([FromServices] AnalysisClient client, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(10));
        try
        {
            var pipeline = await client.Pipeline(Plugin.Current.Configuration, timeout.Token);
            return Ok(new { pipeline });
        }
        catch (HttpRequestException ex) when (ex.StatusCode is System.Net.HttpStatusCode.Unauthorized
            or System.Net.HttpStatusCode.Forbidden)
        {
            return Problem("Worker rejected the token.", statusCode: 502);
        }
        catch (Exception) when (!ct.IsCancellationRequested)
        {
            return Problem("Check the Worker URL, token and schema version.", statusCode: 502);
        }
    }

    [HttpGet("Items/{id:guid}")]
    public ActionResult<JsonElement> Result(Guid id)
    {
        if (!Guid.TryParse(User.FindFirst("Jellyfin-UserId")?.Value, out var userId) || userId == Guid.Empty)
            return Forbid();
        var item = library.GetItemById<Audio>(id, userId);
        if (item is null) return NotFound();
        var result = store.GetResult(id);
        if (result is null || result.Value.GetProperty("revision").GetString() != AnalysisJobs.Revision(item))
            return store.GetJob(id)?.Status is "queued" or "running" ? Accepted() : NotFound();
        Response.Headers.CacheControl = "private, no-cache";
        return result.Value;
    }

    [HttpGet("Jobs/{id:guid}")]
    [Authorize(Policy = "RequiresElevation")]
    public ActionResult<Job> GetJob(Guid id) => store.GetJob(id) is { } job ? job : NotFound();

    [HttpPost("Jobs/{id:guid}")]
    [Authorize(Policy = "RequiresElevation")]
    public IActionResult Enqueue(Guid id)
    {
        if (library.GetItemById<Audio>(id) is null) return NotFound();
        if (!jobs.Enqueue(id)) return StatusCode(503);
        return AcceptedAtAction(nameof(GetJob), new { id });
    }

    [HttpDelete("Jobs/{id:guid}")]
    [Authorize(Policy = "RequiresElevation")]
    public IActionResult Cancel(Guid id) => jobs.Cancel(id) ? Accepted() : NotFound();
}
