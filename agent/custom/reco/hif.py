from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition


@AgentServer.custom_recognition("ProduceHIFConsultationShop")
class ProduceHIFConsultationShop(CustomRecognition):
    def analyze(self, context, argv):
        from ..shop import consultation_grid_visible

        if consultation_grid_visible(argv.image):
            return CustomRecognition.AnalyzeResult(box=[66, 482, 588, 356], detail={"stage": "consultation_shop"})
        return None


@AgentServer.custom_recognition("ProduceHIFDelete")
class ProduceHIFDelete(CustomRecognition):
    def analyze(self, context, argv):
        flag = context.run_recognition(
            "ProduceChooseDeleteFlag",
            argv.image,
            pipeline_override={"ProduceChooseDeleteFlag": {"template": ["produce/delete_icon.png"], "focus": {}}},
        )
        return (
            CustomRecognition.AnalyzeResult(box=list(flag.best_result.box), detail={"stage": "delete"})
            if flag and flag.hit and flag.best_result
            else None
        )


@AgentServer.custom_recognition("ProduceHIFStart")
class ProduceHIFStart(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_start

        box = read_hif_start(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "start_confirmation"}) if box else None


@AgentServer.custom_recognition("ProduceHIFIdolSelection")
class ProduceHIFIdolSelection(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_idol_selection

        box = read_hif_idol_selection(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "hif_idol_selection"}) if box else None


@AgentServer.custom_recognition("ProduceHIFSelectionComplete")
class ProduceHIFSelectionComplete(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_qualifier_result
        from ..hif_selection_route import qualifier_task

        box = read_hif_qualifier_result(context, argv.image) if qualifier_task(context) else None
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "qualifier_complete"}) if box else None


@AgentServer.custom_recognition("ProduceHIFSelectionHomeConfirm")
class ProduceHIFSelectionHomeConfirm(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_qualifier_home_dialog
        from ..hif_selection_route import qualifier_task

        box = read_hif_qualifier_home_dialog(context, argv.image) if qualifier_task(context) else None
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "qualifier_return_home"}) if box else None


@AgentServer.custom_recognition("ProduceHIFChoices")
class ProduceHIFChoices(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_choices

        choices = read_hif_choices(context, argv.image)
        if choices is None:
            return None
        stage, rows = choices
        return CustomRecognition.AnalyzeResult(box=rows[0][1], detail={"stage": stage})


@AgentServer.custom_recognition("ProduceHIFOuting")
class ProduceHIFOuting(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import outing_header

        # Own the page even while its rows animate, so the generic attribute
        # chooser cannot replace the configured ordinal with a random choice.
        box = outing_header(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "outing"}) if box else None


@AgentServer.custom_recognition("ProduceHIFLessonRecovery")
class ProduceHIFLessonRecovery(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_lesson_header

        # Scheduled after reward handlers, before generic clicking. A missed
        # row cannot leave a known course page invisible for twenty minutes.
        if read_hif_lesson_header(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=[0, 0, 200, 180], detail={"stage": "lesson_recovery"})
        return None


@AgentServer.custom_recognition("ProduceHIFResume")
class ProduceHIFResume(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_resume

        box = read_hif_resume(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "cultivation_resume"}) if box else None


@AgentServer.custom_recognition("ProduceHIFSupplyReceipt")
class ProduceHIFSupplyReceipt(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_supply_receipt

        box = read_hif_supply_receipt(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "supply_receipt"}) if box else None


@AgentServer.custom_recognition("ProduceHIFSelectedCardReward")
class ProduceHIFSelectedCardReward(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_selected_card_reward

        box = read_hif_selected_card_reward(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "selected_card_reward"}) if box else None


@AgentServer.custom_recognition("ProduceHIFCustomization")
class ProduceHIFCustomization(CustomRecognition):
    def analyze(self, context, argv):
        from ..customization import read_page

        page = read_page(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=page["back"], detail={"stage": page["stage"]}) if page else None


@AgentServer.custom_recognition("ProduceGuideCustomization")
class ProduceGuideCustomization(CustomRecognition):
    def analyze(self, context, argv):
        from ..customization import read_page

        page = read_page(context, argv.image, guidance=True)
        state = (context.get_node_data("ProduceGuideFlag") or {}).get("attach", {}).get("customization_state", {})
        if page and (page.get("guidance") or (page["stage"] == "menu" and state.get("active"))):
            return CustomRecognition.AnalyzeResult(box=page["back"], detail={"stage": page["stage"]})
        return None


@AgentServer.custom_recognition("ProduceHIFClassEvent")
class ProduceHIFClassEvent(CustomRecognition):
    event_text = "授業"

    def analyze(self, context, argv):
        from ..hif import read_hif_events

        events = read_hif_events(context, argv.image, self.event_text)
        return CustomRecognition.AnalyzeResult(box=events[0][1], detail={"stage": "event"}) if events else None


@AgentServer.custom_recognition("ProduceHIFCourseEvent")
class ProduceHIFCourseEvent(ProduceHIFClassEvent):
    event_text = "レッスン"


@AgentServer.custom_recognition("ProduceHIFShopEntry")
class ProduceHIFShopEntry(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_shop_entry

        box = read_hif_shop_entry(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=box, detail={"stage": "shop_entry"}) if box else None


@AgentServer.custom_recognition("ProduceHIFIntervalShop")
class ProduceHIFIntervalShop(CustomRecognition):
    def analyze(self, context, argv):
        from ..shop import is_interval_shop

        if is_interval_shop(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=[374, 690, 280, 170], detail={"stage": "interval_shop"})
        return None


@AgentServer.custom_recognition("ProduceHIFChange")
class ProduceHIFChange(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_change

        boxes = read_hif_change(context, argv.image)
        return CustomRecognition.AnalyzeResult(box=boxes[0], detail={"stage": "destination"}) if boxes else None


@AgentServer.custom_recognition("ProduceHIFChangeSource")
class ProduceHIFChangeSource(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import is_hif_change_source

        if is_hif_change_source(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=[60, 660, 600, 440], detail={"stage": "source"})
        return None
