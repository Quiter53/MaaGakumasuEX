using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;
using Avalonia.Threading;
using Avalonia.VisualTree;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Controls.Liquid;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.ViewModels.Other;
using MFAAvalonia.ViewModels.Pages;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

internal static class PolicyStrategyChecks
{
    public static void Run(string root, string output, TaskQueueViewModel vm, MaaInterface document, Action<bool, string> check)
    {
        var task = JObject.Parse(File.ReadAllText(Path.Combine(root, "tasks/produce.json")));
        var definition = task["option"]!["出牌与选牌策略"]!.ToObject<MaaInterface.MaaInterfaceOption>()!;
        document.Option!["出牌与选牌策略"] = definition;
        var directory = Path.Combine(output, "policy-config");
        Directory.CreateDirectory(Path.Combine(directory, "config"));
        var configPath = Path.Combine(directory, "config", "policy_experiment.json");
        var fixture = new JObject();
        foreach (var name in new[] { "python", "worker", "loadout_path" })
        {
            var path = Path.Combine(directory, name);
            File.WriteAllText(path, "fixture");
            fixture[name] = path;
        }
        fixture["source_dir"] = directory;
        fixture["automatic_state"] = true;
        File.WriteAllText(configPath, "invalid-json");
        check(!PolicyExperimentStatus.Read(directory).PathsAvailable, "strategy malformed configuration is visible");
        File.WriteAllText(configPath, new JObject(fixture) { ["python"] = "relative-python" }.ToString());
        check(!PolicyExperimentStatus.Read(directory).PathsAvailable, "strategy rejects relative paths in the editor check");
        File.WriteAllText(configPath, new JObject(fixture) { ["worker"] = Path.Combine(directory, "missing-worker") }.ToString());
        check(!PolicyExperimentStatus.Read(directory).PathsAvailable, "strategy missing worker is visible");
        File.WriteAllText(configPath, fixture.ToString());
        check(PolicyExperimentStatus.Read(directory).PathsAvailable, "strategy complete paths await live validation");
        check(File.ReadAllText(configPath) == fixture.ToString(), "editor never changes the experiment configuration");
        File.Delete(configPath);

        foreach (var language in new[] { "zh-CN", "en-US", "ja-JP", "zh-Hant" })
        foreach (var theme in new[] { ThemeVariant.Light, ThemeVariant.Dark })
        {
            LanguageHelper.ChangeLanguage(language);
            Application.Current!.RequestedThemeVariant = theme;
            var selection = new MaaInterface.MaaInterfaceSelectOption { Name = "出牌与选牌策略", Index = 0 };
            var options = new List<MaaInterface.MaaInterfaceSelectOption> { selection };
            var item = new DragItemViewModel(new MaaInterface.MaaInterfaceResource { Name = "test-policy", SelectOptions = options });
            string? saved = null;
            var panel = new StackPanel { Margin = new Thickness(16) };
            new TaskOptionGenerator(vm, () => saved = JsonConvert.SerializeObject(options), directory)
                .GenerateResourceOptionPanelContent(panel, item);
            var window = new Window { Width = 420, Height = 310, Content = panel };
            window.Bind(Window.BackgroundProperty, window.GetResourceObservable("LgCanvasBrush"));
            window.Show(); Dispatcher.UIThread.RunJobs();
            var combo = panel.GetVisualDescendants().OfType<ComboBox>().Single(c => c.Tag?.ToString() == "policy-engine");
            var status = panel.GetVisualDescendants().OfType<TextBlock>().Single(t => t.Tag?.ToString() == "policy-engine-status");
            check(combo.SelectedIndex == 0 && !status.IsEffectivelyVisible, "EX default hides experiment setup " + language + theme);
            check(!string.IsNullOrWhiteSpace(AutomationProperties.GetName(combo)), "strategy selector has accessible name " + language + theme);
            combo.SelectedIndex = 1; Dispatcher.UIThread.RunJobs();
            check(selection.Index == 1 && status.IsEffectivelyVisible && status.Classes.Contains("lg-danger"), "experiment missing setup is visible " + language + theme);
            check(status.Foreground is ISolidColorBrush errorBrush && window.FindResource("LgDangerBrush") is ISolidColorBrush expectedError
                && errorBrush.Color == expectedError.Color, "strategy error uses the theme error color " + language + theme);
            check(status.Text == PolicyExperimentStatus.Read(directory).Message, "strategy status localized " + language + theme);
            check(!status.Text!.Contains("尚未配置") || language is "zh-CN" or "zh-Hant", "strategy status has actual translation " + language + theme);
            var reloaded = JsonConvert.DeserializeObject<List<MaaInterface.MaaInterfaceSelectOption>>(saved!)!;
            check(reloaded[0].Index == 1 && (string?)definition.Cases![1].PipelineOverride!["Produce"]["custom_action_param"]!["policy_engine"] == "auto_gakumas",
                "strategy selection persists the actual agent option " + language + theme);
            combo.SelectedIndex = -1; Dispatcher.UIThread.RunJobs();
            check(selection.Index == 1, "temporary empty strategy does not overwrite saved choice " + language + theme);
            combo.SelectedIndex = 1; Dispatcher.UIThread.RunJobs();
            using (var missing = new RenderTargetBitmap(new PixelSize(420, 310)))
            {
                missing.Render(window);
                missing.Save(Path.Combine(output, $"policy-strategy-missing-{language}-{theme}.png"));
            }
            File.WriteAllText(configPath, fixture.ToString());
            var refresh = panel.GetVisualDescendants().OfType<Button>().Single(b => b.Tag?.ToString() == "policy-engine-refresh");
            refresh.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Dispatcher.UIThread.RunJobs();
            check(!status.Classes.Contains("lg-danger") && status.Text == PolicyExperimentStatus.Read(directory).Message,
                "strategy recheck reads updated configuration " + language + theme);
            check(status.Foreground is ISolidColorBrush textBrush && window.FindResource("LgTextMainBrush") is ISolidColorBrush expectedText
                && textBrush.Color == expectedText.Color, "strategy text follows light and dark themes " + language + theme);
            window.Measure(new Size(420, 310)); window.Arrange(new Rect(0, 0, 420, 310));
            check(combo.Bounds.Width <= panel.Bounds.Width && status.Bounds.Width <= panel.Bounds.Width,
                "strategy controls fit narrow panel " + language + theme);
            using var bitmap = new RenderTargetBitmap(new PixelSize(420, 310)); bitmap.Render(window);
            bitmap.Save(Path.Combine(output, $"policy-strategy-{language}-{theme}.png"));
            combo.SelectedIndex = 0; Dispatcher.UIThread.RunJobs();
            check(selection.Index == 0 && !status.IsEffectivelyVisible, "switching back selects EX " + language + theme);
            File.Delete(configPath);
            window.Close();
        }
        LanguageHelper.ChangeLanguage("zh-CN");
        foreach (var property in ((JObject)task["option"]!).Properties())
            document.Option![property.Name] = property.Value.ToObject<MaaInterface.MaaInterfaceOption>()!;
        var difficulty = new MaaInterface.MaaInterfaceSelectOption { Name = "培育难度", Index = 2 };
        var hifPolicy = new MaaInterface.MaaInterfaceSelectOption { Name = "出牌与选牌策略", Index = 0 };
        var scenarioPanel = new StackPanel();
        var scenarioItem = new DragItemViewModel(new MaaInterface.MaaInterfaceResource {
            Name = "test-hif-policy", SelectOptions = [difficulty, hifPolicy] });
        new TaskOptionGenerator(vm, () => { }, directory).GenerateResourceOptionPanelContent(scenarioPanel, scenarioItem);
        var scenarioWindow = new Window { Width = 700, Height = 900, Content = new ScrollViewer { Content = scenarioPanel } };
        scenarioWindow.Show(); Dispatcher.UIThread.RunJobs();
        check(hifPolicy.Index == 0, "new shared HIF option uses EX default");
        var engine = scenarioPanel.GetVisualDescendants().OfType<ComboBox>().Single(c => c.Tag?.ToString() == "policy-engine");
        engine.SelectedIndex = 1; Dispatcher.UIThread.RunJobs();
        var stage = scenarioPanel.GetVisualDescendants().OfType<SegmentedControl>().Single(c =>
            c.ItemsSource!.Cast<MaaInterface.MaaInterfaceOptionCase>().Any(choice => choice.Name == "选拔"));
        stage.SelectedIndex = 1; Dispatcher.UIThread.RunJobs();
        check(hifPolicy.Index == 1 && scenarioPanel.GetVisualDescendants().OfType<ComboBox>()
            .Count(c => c.Tag?.ToString() == "policy-engine") == 1, "HIF main battle keeps the shared strategy selection");
        stage.SelectedIndex = 0; Dispatcher.UIThread.RunJobs();
        check(hifPolicy.Index == 1, "HIF qualifiers keep the shared strategy selection");
        var scenario = scenarioPanel.GetVisualDescendants().OfType<SegmentedControl>().Single(c =>
            c.ItemsSource!.Cast<MaaInterface.MaaInterfaceOptionCase>().Any(choice => choice.Name == "HIF"));
        foreach (var index in new[] { 0, 1 })
        {
            scenario.SelectedIndex = index; Dispatcher.UIThread.RunJobs();
            check(scenarioPanel.GetVisualDescendants().OfType<ComboBox>().Count(c => c.Tag?.ToString() == "policy-engine") == 1,
                "top-level strategy selector remains visible " + index);
        }
        scenario.SelectedIndex = 2; Dispatcher.UIThread.RunJobs();
        check(hifPolicy.Index == 1,
            "returning to HIF restores its prior engine selection");
        scenarioWindow.Close();
    }
}
