"""Preparation entry for the opt-in automatic HIF inventory reader."""
import re
import unicodedata

from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition

from ..shop import ocr
from ..policy_experiment import current


def preparation_day(context, image):
    if not ocr(context, image, [150, 820, 440, 90], ['行動.*選択']):
        return None
    rows = ocr(context, image, [25, 25, 200, 140], ['.*'])
    text = unicodedata.normalize('NFKC', ''.join(row.text for row in sorted(rows, key=lambda r: r.box[1])))
    text = ''.join(text.split())
    if 'インターバル' in text:
        return 'interval'
    days = [re.fullmatch(r'([1-6])日', unicodedata.normalize('NFKC', row.text).replace(' ', ''))
            for row in rows if 75 <= row.box[1] < 160]
    days = [int(match[1]) for match in days if match]
    return days[0] if '本戦まで' in text and len(days) == 1 else None


@AgentServer.custom_recognition('ProduceHIFPolicyPreparation')
class ProduceHIFPolicyPreparation(CustomRecognition):
    def analyze(self, context, argv):
        session = current(context)
        if not session or not session.config.get('automatic_state'):
            return None
        day = preparation_day(context, argv.image)
        if day is not None and day != getattr(session, 'prepared_day', None):
            return CustomRecognition.AnalyzeResult(box=[0, 0, 1, 1], detail='hif_inventory')
        return None


@AgentServer.custom_action('ProduceHIFPreparePolicy')
class ProduceHIFPreparePolicy(CustomAction):
    def run(self, context, argv):
        session = current(context)
        return bool(session and session.prepare_inventory(context))


@AgentServer.custom_recognition('ProduceHIFPolicyRoundEnd')
class ProduceHIFPolicyRoundEnd(CustomRecognition):
    def analyze(self, context, argv):
        from ..hif import read_hif_round_result
        session = current(context)
        if session and session.config.get('automatic_state'):
            box = read_hif_round_result(context, argv.image)
            if box:
                return CustomRecognition.AnalyzeResult(box=box, detail='hif_standings')
        return None


@AgentServer.custom_action('ProduceHIFPolicyNextRound')
class ProduceHIFPolicyNextRound(CustomAction):
    def run(self, context, argv):
        from ..hif import read_hif_round_result
        session = current(context)
        controller = context.tasker.controller
        box = read_hif_round_result(context, controller.post_screencap().wait().get())
        if not box or not session or not session.finish_round(context):
            return False
        x, y, width, height = box
        return bool(controller.post_click(x+width//2, y+height//2).wait().succeeded)
