using System.Reflection;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.VisualTree;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

internal static class HifQualifierChecks
{
    public static void Run(TaskQueueViewModel vm, Window probe, StackPanel panel, string output, Action<bool, string> check)
    {
        var source = vm.TaskItemViewModels.First(x => x.InterfaceItem?.Entry == "Produce");
        var factory = typeof(TaskOptionGenerator).GetMethod("CreateDefaultSelectOption", BindingFlags.NonPublic | BindingFlags.Static)!;
        var add = typeof(TaskOptionGenerator).GetMethod("AddOption", BindingFlags.NonPublic | BindingFlags.Instance)!;
        var process = typeof(MaaProcessor).GetMethod("ProcessOptions", BindingFlags.NonPublic | BindingFlags.Instance)!;
        var builder = new TaskOptionGenerator(vm, () => { });
        var definitions = MaaProcessor.Interface!.Option!;
        MaaInterface.MaaInterfaceSelectOption Option(string name) =>
            (MaaInterface.MaaInterfaceSelectOption)factory.Invoke(null, [name])!;
        JArray Payload(MaaInterface.MaaInterfaceSelectOption top)
        {
            object?[] args = [new MaaToken(), new List<MaaInterface.MaaInterfaceSelectOption> { top }, null, null];
            process.Invoke(vm.Processor, args);
            return JArray.Parse(args[0]!.ToString()!);
        }
        void Choose(string name, string value)
        {
            var choices = definitions[name].Cases!;
            var selector = panel.GetVisualDescendants().OfType<SelectingItemsControl>()
                .Single(x => ReferenceEquals(x.ItemsSource, choices));
            selector.SelectedIndex = choices.Select((c, i) => (c, i)).Single(v => v.c.Name == value).i;
            probe.UpdateLayout();
        }
        var scenario = Option("培育难度");
        panel.Children.Clear();
        add.Invoke(builder, [panel, scenario, source, true]);
        probe.UpdateLayout();
        Choose("培育难度", "HIF");
        Choose("「HIF」类型", "选拔");
        check(Payload(scenario).Any(n => (string?)n["ProduceHIFSelectionStrategy"]?["attach"]?["mode"] == "classic"),
            "new qualifier keeps existing calendar by default");
        Choose("HIF选拔路线", "打分压缩");
        check(Payload(scenario).Any(n => (string?)n["ProduceHIFSelectionStrategy"]?["attach"]?["course_priority"] == "review"),
            "score route defaults to covering all three criteria");
        Choose("HIF选拔路线", "做卡模式");
        Choose("HIF做卡路线", "SS／SSS 副卡精刷");
        Choose("HIF过渡打分牌", "指定一张");
        Choose("HIF选课取舍", "SP优先");
        Choose("HIF审查类型", "单极型");
        Choose("HIF主练属性", "Da");
        Choose("HIF支援预留次数", "2");
        var stars = panel.GetVisualDescendants().OfType<ToggleSwitch>().Single(x => (string?)x.Tag == "HIF优先补星");
        check(stars.IsChecked == false, "extra outings for stars are opt-in");
        stars.IsChecked = true;
        probe.UpdateLayout();
        var type = scenario.SubOptions!.Single(o => o.Name == "「HIF」类型");
        var mode = type.SubOptions!.Single(o => o.Name == "HIF选拔路线");
        var goals = mode.SubOptions!.Single(o => o.Name == "HIF做卡目标");
        var route = mode.SubOptions!.Single(o => o.Name == "HIF做卡路线");
        var helper = route.SubOptions!.Single(o => o.Name == "HIF过渡打分牌").SubOptions!.Single(o => o.Name == "HIF过渡牌选择");
        check(TaskTargetControl.Handles(goals.Name) && TaskTargetControl.Handles(helper.Name), "both HIF editors use the card picker");
        var editor = new MemoryTargetDialog(AppPaths.InstallRoot, false, "[]", qualifier:true);
        check(editor.Serialize() == "[]" && editor.Filter(0).All(c => c.Origin == "none" && c.Rarity is "SSR" or "SR" or "R"),
            "empty qualifier goals fall back and the picker only lists ordinary skill cards");
        check(editor.Select(0, editor.Cards.Single(c => c.Name == "国民的アイドル")), "national idol selectable");
        editor.Targets[0].Upgrade = "base";
        for (var i = 1; i < 6; i++) check(editor.AddTarget(), $"add goal {i + 1}");
        check(!editor.AddTarget(), "qualifier caps goals at six");
        goals.Data["targets"] = editor.Serialize();
        var restored = new MemoryTargetDialog(AppPaths.InstallRoot, false, goals.Data["targets"]!, qualifier:true);
        check(restored.Targets.Count == 1 && restored.Targets[0].Upgrade == "base", "base status survives save and reload");
        var bridge = new MemoryTargetDialog(AppPaths.InstallRoot, false, "[]", qualifier:true, bridge:true);
        check(!bridge.AddTarget() && bridge.Select(0, bridge.Cards.Single(c => c.Name == "脚光")), "one explicit bridge");
        helper.Data["targets"] = bridge.Serialize();
        panel.Children.Clear();
        add.Invoke(builder, [panel, scenario, source, true]);
        probe.MinHeight = probe.Height = 910;
        Program.Pump(250);
        check(panel.Bounds.Height <= probe.ClientSize.Height, $"qualifier overview fits at {panel.Bounds.Height}/{probe.ClientSize.Height}");
        Program.Save(probe, Path.Combine(output, "hif-qualifier.png"));
        probe.MinHeight = 0;
        probe.Height = 700;
        var payload = Payload(scenario);
        var settings = new JObject();
        foreach (var node in payload)
            if (node["ProduceHIFSelectionStrategy"]?["attach"] is JObject part) settings.Merge(part);
        check((string?)settings["mode"] == "memory" && (string?)settings["route"] == "side" && (string?)settings["bridge"] == "custom"
            && (string?)JArray.Parse((string)settings["targets"]!)[0]["name"] == "国民的アイドル"
            && (string?)JArray.Parse((string)settings["helper"]!)[0]["name"] == "脚光", "pipeline contains route, versioned targets and bridge");
        check((string?)settings["course_priority"] == "sp" && (string?)settings["review"] == "peak"
            && (bool?)settings["star_first"] == true && (bool?)settings["shop_delete"] == true
            && (string?)settings["training"] == "Da" && settings["pending"]?.Type == JTokenType.Integer
            && (int?)settings["pending"] == 2, "lesson trade-offs and support reserve survive a UI rebuild");
        Choose("HIF做卡路线", "SSS 主卡盲刷");
        check(!Payload(scenario).Any(n => n["ProduceHIFSelectionStrategy"]?["attach"]?["helper"] != null),
            "hidden bridge is not passed to main-card mode");
        Choose("「HIF」类型", "本战");
        check(!Payload(scenario).Any(n => n["ProduceHIFSelectionStrategy"] != null), "qualifier disabled outside qualifiers");
        var retries = Option("小饮料开局局数上限");
        retries.Data["attempts"] = "7";
        check(Payload(retries).Any(n => (string?)n["ProduceDrinkOpening"]?["custom_action_param"]?["attempts"] == "7"),
            "opening attempt limit reaches the separate task");
        panel.Children.Clear();
        panel.Children.Add(restored);
        Program.Pump(250);
        Program.Save(probe, Path.Combine(output, "hif-goal.png"));
        panel.Children.Clear();
    }
}
