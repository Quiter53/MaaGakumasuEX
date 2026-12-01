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
    match = re.search(r'本戦まで([1-6])日', text)
    return int(match[1]) if match else None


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
