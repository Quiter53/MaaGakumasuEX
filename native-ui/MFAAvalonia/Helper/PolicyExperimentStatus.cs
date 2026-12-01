using System;
using System.IO;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace MFAAvalonia.Helper;

/// <summary>Show configuration paths in the editor; the agent validates live state at task start.</summary>
public static class PolicyExperimentStatus
{
    public static (bool PathsAvailable, string Message) Read(string installRoot)
    {
        var path = Path.Combine(installRoot, "config", "policy_experiment.json");
        if (!File.Exists(path))
            return (false, ExText.T("尚未配置 auto-gakumas。请按实验说明运行安装器，生成策略配置。"));
        try
        {
            var config = JObject.Parse(File.ReadAllText(path));
            foreach (var (field, label, directory) in new[] {
                ("python", "Python", false), ("worker", "策略脚本", false),
                ("source_dir", "源码目录", true), ("loadout_path", "编队文件", false) })
            {
                var value = config[field]?.Type == JTokenType.String ? (string?)config[field] : null;
                if (string.IsNullOrWhiteSpace(value) || !Path.IsPathFullyQualified(value)
                    || !(directory ? Directory.Exists(value) : File.Exists(value)))
                    return (false, string.Format(ExText.T("auto-gakumas 的 {0} 路径未就绪，请检查 config/policy_experiment.json。"), ExText.T(label)));
            }
            return (true, ExText.T(config["automatic_state"]?.Type == JTokenType.Boolean && (bool)config["automatic_state"]!
                ? "已连接 auto-gakumas。HIF 本战开始后自动读取牌组、回忆和战斗状态。"
                : "配置路径已确认。开始时核对当前编队与场景。"));
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or ArgumentException)
        {
            return (false, ExText.T("auto-gakumas 配置无法读取，请检查 config/policy_experiment.json。"));
        }
    }
}
