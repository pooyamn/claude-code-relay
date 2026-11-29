using System.Text.Json;

namespace KhadangRouter;

public sealed partial class Router
{
    // Keep the request until the matching native tool_result arrives. A tool
    // presentation, a subagent frame, or text that resembles a path cannot send.
    private void ObserveClaudeFileRequest(Session session, JsonElement block)
    {
        if (block.GetProperty("name").GetString() != "SendUserFile" ||
            !block.TryGetProperty("id", out var id) || id.GetString() is not { Length: > 0 and <= 200 } toolId ||
            !block.TryGetProperty("input", out var input) || input.ValueKind != JsonValueKind.Object ||
            !input.TryGetProperty("files", out var paths) || paths.ValueKind != JsonValueKind.Array) return;
        var key = $"claude/file-tool/{session.Binding.ThreadId}/{toolId}";
        var files = paths.GetArrayLength() is > 0 and <= 16
            ? paths.EnumerateArray().Where(p => p.ValueKind == JsonValueKind.String).Select(p => p.GetString()!).ToArray() : [];
        bool valid = files.Length == paths.GetArrayLength() && files.Length > 0 && files.All(OutboundFiles.LiteralPath);
        ledger.Exec("INSERT OR IGNORE INTO meta VALUES (?,?)", key, JsonSerializer.Serialize(new {
            binding = session.Binding, files = valid ? files.Distinct(StringComparer.Ordinal).ToArray() : [], state = "waiting" }));
    }

    private void ObserveClaudeFileResult(Session session, string toolId, JsonElement result)
    {
        var key = $"claude/file-tool/{session.Binding.ThreadId}/{toolId}";
        if (ledger.Get(key) is not { } request || request.GetProperty("state").GetString() != "waiting" ||
            request.GetProperty("binding").Deserialize<Binding>() != session.Binding) return;
        var failed = result.TryGetProperty("is_error", out var error) && error.ValueKind != JsonValueKind.False;
        ledger.Transaction(() => {
            if (!failed) ledger.Put($"claude/file-ready/{session.Binding.ThreadId}/{toolId}", request);
            ledger.Put(key, new { state = failed ? "failed" : "observed" });
        });
        if (!failed) DrainClaudeFiles(session);
    }

    private void DrainClaudeFiles(Session session)
    {
        if (session.Initializing || session.PreserveSavedBubble) return;
        var prefix = $"claude/file-ready/{session.Binding.ThreadId}/";
        foreach (var row in ledger.Query("SELECT key,value FROM meta WHERE key>=? AND key<? ORDER BY rowid", prefix, prefix[..^1] + "0"))
        {
            var request = JsonSerializer.Deserialize<JsonElement>(row[1]!);
            if (request.GetProperty("binding").Deserialize<Binding>() != session.Binding) continue;
            var paths = request.GetProperty("files").Deserialize<string[]>()!;
            ledger.Transaction(() => {
                if (paths.Length == 0) FileNotice(session, "Attachment not sent: Claude supplied an invalid file list.");
                else session.PendingFiles.Enqueue(new FinalAnswerState { Completed = true,
                    Files = paths.Select(path => new FileDelivery { Path = path }).ToList() });
                Persist(session);
                ledger.Exec("DELETE FROM meta WHERE key=?", row[0]);
            });
        }
    }
}
