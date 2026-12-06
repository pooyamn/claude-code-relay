using System.Globalization;
using System.Text.Json;

namespace KhadangRouter;

public sealed partial class Router
{
    private async Task<TopicCreateResult> ProvisionTopic(long updateId, JsonElement message, Binding source,
        TopicCreateRequest request, CancellationToken stop)
    {
        if (linuxRpc == null) throw new InvalidOperationException("Native Codex transport unavailable");
        TopicProvisioner provisioner;
        lock (topicProvisionerGate) provisioner = topicProvisioner ??= new TopicProvisioner(policy, ledger, telegram, linuxRpc, (binding, _) => {
            policy.ValidateBindings(ledger.Bindings().Append(binding).ToArray());
            if (sessions.ContainsKey(binding.Address) || sessions.Values.Any(s => s.Binding.ThreadId == binding.ThreadId))
                throw new InvalidDataException("Duplicate live binding; no repoint");
            ledger.Bind(binding);
            if (!sessions.TryAdd(binding.Address, new Session(binding, linuxRpc)))
                throw new InvalidDataException("Live topic registration collision");
            RequestStatus(); return Task.CompletedTask;
        });
        await starts.WaitAsync(stop);
        try
        {
            if (sessions.Values.Count(s => s.Busy || s.Initializing) >= policy.MaximumSessions)
                throw new InvalidOperationException("Active session cap reached; topic request retained without creation");
            var wait = lastStart.AddSeconds(policy.StartSpacingSeconds) - DateTimeOffset.UtcNow;
            if (wait > TimeSpan.Zero) await Task.Delay(wait, stop);
            var created = await provisioner.Create(updateId, message, source, request, stop);
            if (created.Phase == "ready") lastStart = DateTimeOffset.UtcNow;
            return created;
        }
        finally { starts.Release(); }
    }

    // A controller can complete an earlier, authenticated topic request after
    // an upgrade. Read the original update; never send it to a model or accept
    // a replacement title, destination, sender or command from the file.
    private async Task ReadRetainedTopicRequest(CancellationToken stop)
    {
        if (!OperatingSystem.IsWindows()) return;
        var folder = Path.Combine(policy.StateDirectory, "topic-requests");
        if (!Directory.Exists(folder)) return;
        WindowsPipePeer.RequireSystem();
        WindowsPipePeer.ProtectedPath(folder, policy.StateDirectory, true);
        foreach (var file in Directory.EnumerateFiles(folder, "*.request").Take(1))
        {
            var key = Path.GetFileNameWithoutExtension(file);
            if (!long.TryParse(key, NumberStyles.None, CultureInfo.InvariantCulture, out var id)) return;
            var claimed = Path.ChangeExtension(file, ".claimed");
            if (File.Exists(claimed)) return;
            WindowsPipePeer.ProtectedPath(file, policy.StateDirectory, false);
            File.Move(file, claimed);
            try
            {
                if (new FileInfo(claimed).Length > 64) throw new InvalidDataException("Invalid source thread");
                var thread = File.ReadAllText(claimed).Trim();
                var rows = ledger.Query("SELECT payload FROM updates WHERE id=? AND status='accepted'", id);
                if (rows.Count != 1) throw new InvalidDataException("Previously accepted owner update required");
                using var doc = JsonDocument.Parse(rows[0][0]!);
                var msg = doc.RootElement.GetProperty("message");
                if (!policy.OwnerMessage(msg) || !policy.TryAddress(msg, out var address) ||
                    !sessions.TryGetValue(address, out var source) || source.Binding.ThreadId != thread ||
                    !msg.TryGetProperty("text", out var text) || text.ValueKind != JsonValueKind.String ||
                    !TopicCreateRequest.TryParse(text.GetString()!, policy.BotUsername, source.Binding.Backend, out var request))
                    throw new InvalidDataException("Original owner, current binding and exact topic command required");
                var result = await ProvisionTopic(id, msg, source.Binding, request!, stop);
                File.WriteAllText(Path.ChangeExtension(file, ".result"), JsonSerializer.Serialize(result));
            }
            catch (Exception error) when (error is not OperationCanceledException)
            {
                File.WriteAllText(Path.ChangeExtension(file, ".failure"), JsonSerializer.Serialize(new { id, type = error.GetType().Name }));
            }
        }
    }
}
